"""One WeKnora connection pool and binding state per application lifespan."""
import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from itertools import islice
from types import MappingProxyType
from typing import Literal

import httpx

from ..runtime.contracts import Documents, KnowledgeSource as Source, SearchStatus, WholeLibrary
from ..runtime.errors import valid_public_text
from .config import KnowledgeConfig, valid_name

MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def _citation_text(value):
    # A link can also be embedded in a label, for example in Markdown.
    return valid_public_text(value) and not re.search(r"(?<!\w)//\S", value)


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
                if _citation_text(sheet) and type(first) is int and type(last) is int and 0 < first <= last:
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

    @property
    def key(self):
        return self.source.document_id, self.source.version, self.source.chunk_id


@dataclass(frozen=True)
class LibraryResult:
    status: SearchStatus
    chunks: tuple[Chunk, ...] = ()
    truncated: bool = False
    transport_error: bool = False


def _document_title(row):
    for key in ("knowledge_title", "knowledge_filename"):
        title = row.get(key)
        if _citation_text(title):
            return title


def _verified_chunk(row, name, library_id, scope) -> Chunk | None:
    if not isinstance(row, dict) or row.get("knowledge_base_id") != library_id:
        return None
    document_id, chunk_id = row.get("knowledge_id"), row.get("id")
    if not all(valid_name(value) and _citation_text(value) for value in (document_id, chunk_id)):
        return None
    if isinstance(scope, Documents) and document_id not in scope.ids:
        return None
    title = _document_title(row)
    if not title or not valid_public_text(row.get("content")):
        return None
    source = Source(name, document_id, chunk_id, title, location=_location(row.get("source_locators")))
    return Chunk(row["content"], source)


class WeKnora:
    def __init__(self, config: KnowledgeConfig, client: httpx.AsyncClient):
        self.config = config
        self.client = client
        self.invalid: set[str] = set()
        self._names = {binding.id: name for name, binding in config.libraries.items()}

    def status(self, name: str) -> Literal["enabled", "disabled", "invalid_binding"]:
        if not self.config.libraries[name].enabled:
            return "disabled"
        return "invalid_binding" if name in self.invalid else "enabled"

    def contains_key(self, text: str) -> bool:
        return self.client.headers["X-API-Key"] in text

    async def _request(self, method, path, **kwargs):
        async with asyncio.timeout(self.config.timeout_seconds), self.client.stream(method, path, **kwargs) as response:
            # Request identity encoding so a decoder cannot expand one chunk
            # beyond the budget before the byte counter sees it.
            if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                raise ValueError("Unexpected knowledge response encoding")
            if int(response.headers.get("content-length", "0")) > MAX_RESPONSE_BYTES:
                raise ValueError("Knowledge response too large")
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise ValueError("Knowledge response too large")
                data.extend(chunk)
            return response, data

    async def search(self, name: str, query: str, scope: WholeLibrary | Documents) -> LibraryResult:
        if (binding := self.status(name)) != "enabled":
            return LibraryResult(binding)
        library_id = self.config.libraries[name].id
        target = ({"knowledge_base_ids": [library_id]} if isinstance(scope, WholeLibrary)
                  else {"knowledge_ids": sorted(scope.ids)})
        try:
            response, data = await self._request("POST", "knowledge-search", json={
                **target, "query": query, "match_count": self.config.match_count,
                "vector_threshold": self.config.vector_threshold,
            })
            if response.status_code == 410:
                # Explicit deployment signal only. Stock WeKnora errors are ambiguous.
                body = json.loads(data)
                error = body.get("error") if isinstance(body, dict) else None
                if (isinstance(error, dict) and body.get("success") is False
                        and error.get("code") == "KNOWLEDGE_BASE_DELETED"
                        and error.get("knowledge_base_id") == library_id):
                    self.invalid.add(name)
                    return LibraryResult("invalid_binding")
            response.raise_for_status()
            body = json.loads(data)
        except (TimeoutError, httpx.TimeoutException):
            return LibraryResult("timeout")
        except (httpx.NetworkError, httpx.RemoteProtocolError):
            return LibraryResult("unavailable", transport_error=True)
        except (httpx.HTTPError, ValueError, RecursionError):
            return LibraryResult("unavailable")
        if not _valid_response(body):
            return LibraryResult("unavailable")
        rows = body["data"]
        if not _valid_rerank(body.get("meta", {}), rows):
            return LibraryResult("unavailable")
        chunks = {}
        status: SearchStatus = "hit" if rows else "empty"
        for row in rows:
            chunk = _verified_chunk(row, name, library_id, scope)
            if chunk is None:
                # Keep independently verified rows, but do not satisfy a required search.
                status = "unavailable"
            elif chunks.setdefault(chunk.key, chunk).text != chunk.text:
                # A conflicting duplicate cannot replace the first hit, even past the limit.
                status = "unavailable"
        limit = self.config.match_count
        return LibraryResult(status, tuple(islice(chunks.values(), limit)), truncated=len(chunks) > limit)

    async def directory(self) -> tuple[str, list[tuple[str, str, str | None]]]:
        try:
            response, data = await self._request("GET", "knowledge-bases")
            if response.status_code in (401, 403):
                return "authentication_failed", []
            response.raise_for_status()
            body = json.loads(data)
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


def _kept_image(row) -> bool:
    return (isinstance(row, dict) and row.get("chunk_type") == "image_vector"
            and isinstance(row.get("metadata"), dict) and row["metadata"].get("kept_by") == "image_vector")


def _valid_rerank(meta, rows) -> bool:
    """Check diagnostics against raw rows, before filtering or deduplication."""
    rerank = meta.get("rerank", {}) if isinstance(meta, dict) else None
    if not isinstance(rerank, dict) or rerank.get("error"):
        return False
    count = rerank.get("result_count", len(rows))
    if type(count) is not int or count != len(rows):
        return False
    if "outcome" in rerank and not valid_name(rerank["outcome"]):
        return False
    candidates = rerank.get("candidate_count")
    if "candidate_count" in rerank and (type(candidates) is not int or candidates < 0):
        return False
    match rerank.get("outcome"):
        case "model_error" | "model_unavailable":
            return False
        case "no_candidates":
            return count == 0 and candidates in (None, 0)
        case "all_below_threshold" | "fallback_top1" as outcome:
            # WeKnora appends kept images after deciding the threshold outcome.
            # Only marked rows still present after upstream merging count as extras.
            kept = sum(_kept_image(row) for row in rows)
            reported = rerank.get("images_kept", kept)
            if type(reported) is not int or reported < kept:
                return False
            expected = 1 if outcome == "fallback_top1" else 0
            return candidates != 0 and count == expected + kept
        case "ok" | "threshold_degraded":
            return count > 0 and candidates != 0
    return True


@asynccontextmanager
async def open_knowledge(config: KnowledgeConfig | None):
    if config is None:
        yield None
        return
    async with httpx.AsyncClient(base_url=config.base_url, timeout=config.timeout_seconds, trust_env=False,
                                 headers={"X-API-Key": os.environ[config.key_env], "Accept-Encoding": "identity"}) as client:
        yield WeKnora(config, client)
