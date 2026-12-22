"""One WeKnora connection pool and binding state per application lifespan."""
import asyncio
import os
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import MappingProxyType

import httpx

from ..runtime.contracts import Documents, WholeLibrary
from ..runtime.errors import valid_public_text
from .config import KnowledgeConfig, valid_name


@dataclass(frozen=True)
class Source:
    library: str
    document_id: str
    chunk_id: str
    title: str
    version: str | None = None
    location: Mapping[str, int | str] | None = field(default=None, hash=False)

    def public(self):
        item = dict(library=self.library, document_id=self.document_id, chunk_id=self.chunk_id, title=self.title)
        if self.version is not None:
            item["version"] = self.version
        if self.location:
            item["location"] = dict(self.location)
        return item


def _location(locators):
    """Return the first usable position, excluding quotes, hashes and raw metadata."""
    if not isinstance(locators, list):
        return None
    for locator in locators:
        if not isinstance(locator, dict):
            continue
        match locator.get("type"):
            case "pdf" | "section" | "docx" | "slide" as kind:
                key = {"pdf": "page", "docx": "block"}.get(kind, kind)
                value = locator.get(key)
                if type(value) is int and value > 0:
                    return MappingProxyType({key: value})
            case "sheet":
                sheet, first, last = locator.get("sheet"), locator.get("row_start"), locator.get("row_end")
                if valid_public_text(sheet) and type(first) is int and type(last) is int and 0 < first <= last:
                    return MappingProxyType(dict(sheet=sheet, row_start=first, row_end=last))
            case "time" | "text" as kind:
                start, end = ("start_ms", "end_ms") if kind == "time" else ("start", "end")
                # The upstream omits zero offsets.
                first, last = locator.get(start, 0), locator.get(end)
                if type(first) is int and type(last) is int and 0 <= first < last:
                    return MappingProxyType({key: locator[key] for key in (start, end) if key in locator})
    return None


@dataclass(frozen=True)
class Chunk:
    text: str = field(repr=False)
    source: Source


@dataclass(frozen=True)
class LibraryResult:
    status: str
    chunks: tuple[Chunk, ...] = ()
    truncated: bool = False


def _verified_chunk(row, name, library_id, scope) -> Chunk | None:
    if not isinstance(row, dict) or row.get("knowledge_base_id") != library_id:
        return None
    document_id, chunk_id = row.get("knowledge_id"), row.get("id")
    if not valid_name(document_id) or not valid_name(chunk_id):
        return None
    if isinstance(scope, Documents) and document_id not in scope.ids:
        return None
    title = row.get("knowledge_title")
    if not valid_public_text(title):
        title = row.get("knowledge_filename")
    if not valid_public_text(title) or not valid_public_text(row.get("content")):
        return None
    source = Source(name, document_id, chunk_id, title, location=_location(row.get("source_locators")))
    return Chunk(row["content"], source)


class WeKnora:
    def __init__(self, config: KnowledgeConfig, client: httpx.AsyncClient):
        self.config = config
        self.client = client
        self.invalid: set[str] = set()
        self._names = {binding.id: name for name, binding in config.libraries.items()}

    def status(self, name: str) -> str:
        if not self.config.libraries[name].enabled:
            return "disabled"
        return "invalid_binding" if name in self.invalid else "enabled"

    async def search(self, name: str, query: str, scope: WholeLibrary | Documents) -> LibraryResult:
        if (status := self.status(name)) != "enabled":
            return LibraryResult(status)
        library_id = self.config.libraries[name].id
        target = ({"knowledge_base_ids": [library_id]} if isinstance(scope, WholeLibrary)
                  else {"knowledge_ids": sorted(scope.ids)})
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                response = await self.client.post("knowledge-search", json={
                    **target, "query": query, "match_count": self.config.match_count,
                    "vector_threshold": self.config.vector_threshold,
                })
            if response.status_code == 410:
                # Explicit deployment signal only. Stock WeKnora errors are ambiguous.
                body = response.json()
                error = body.get("error") if isinstance(body, dict) else None
                if (isinstance(error, dict) and body.get("success") is False
                        and error.get("code") == "KNOWLEDGE_BASE_DELETED"
                        and error.get("knowledge_base_id") == library_id):
                    self.invalid.add(name)
                    return LibraryResult("invalid_binding")
            response.raise_for_status()
            body = response.json()
        except (TimeoutError, httpx.TimeoutException):
            return LibraryResult("timeout")
        except (httpx.HTTPError, ValueError, RecursionError):
            return LibraryResult("unavailable")
        if not _valid_response(body):
            return LibraryResult("unavailable")
        meta = body.get("meta", {})
        rerank = meta.get("rerank", {}) if isinstance(meta, dict) else None
        if (not isinstance(rerank, dict) or rerank.get("error")
                or rerank.get("outcome") in ("model_error", "model_unavailable")):
            return LibraryResult("unavailable")
        rows = body["data"]
        chunks = []
        status = "hit" if rows else "empty"
        for row in rows:
            chunk = _verified_chunk(row, name, library_id, scope)
            if chunk is None:
                # Keep independently verified rows, but do not satisfy a required search.
                status = "unavailable"
            else:
                chunks.append(chunk)
        limit = self.config.match_count
        return LibraryResult(status, tuple(chunks[:limit]), truncated=len(chunks) > limit)

    async def directory(self) -> tuple[str, list[tuple[str, str, str | None]]]:
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                response = await self.client.get("knowledge-bases")
            if response.status_code in (401, 403):
                return "authentication_failed", []
            response.raise_for_status()
            body = response.json()
        except (TimeoutError, httpx.TimeoutException):
            return "timeout", []
        except (httpx.HTTPError, ValueError, RecursionError):
            return "unavailable", []
        if not _valid_response(body):
            return "unavailable", []
        entries = []
        for item in body["data"]:
            if (not isinstance(item, dict) or not valid_name(item.get("id"))
                    or not valid_name(item.get("name"))):
                return "unavailable", []
            entries.append((item["id"], item["name"], self._names.get(item["id"])))
        return "ok", entries


def _valid_response(body):
    return (isinstance(body, dict) and body.get("success") is True
            and isinstance(body.get("data"), list) and not body.get("error"))


@asynccontextmanager
async def open_knowledge(config: KnowledgeConfig | None):
    if config is None:
        yield None
        return
    async with httpx.AsyncClient(base_url=config.base_url, timeout=config.timeout_seconds,
                                 headers={"X-API-Key": os.environ[config.key_env]}) as client:
        yield WeKnora(config, client)
