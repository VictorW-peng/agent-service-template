"""One WeKnora connection pool and binding state per application lifespan."""
import asyncio
import os
from contextlib import asynccontextmanager

import httpx

from .config import KnowledgeConfig, valid_name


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
        if (not isinstance(body, dict) or body.get("success") is not True
                or not isinstance(body.get("data"), list)):
            return "unavailable", []
        entries = []
        for item in body["data"]:
            if (not isinstance(item, dict) or not valid_name(item.get("id"))
                    or not valid_name(item.get("name"))):
                return "unavailable", []
            entries.append((item["id"], item["name"], self._names.get(item["id"])))
        return "ok", entries


@asynccontextmanager
async def open_knowledge(config: KnowledgeConfig | None):
    if config is None:
        yield None
        return
    async with httpx.AsyncClient(base_url=config.base_url, timeout=config.timeout_seconds,
                                 headers={"X-API-Key": os.environ[config.key_env]}) as client:
        yield WeKnora(config, client)
