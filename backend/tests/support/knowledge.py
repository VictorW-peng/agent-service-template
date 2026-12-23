"""Local deployment and HTTP fixtures shared across knowledge tests."""
import json

import httpx
import pytest

from app.framework.config import paths


def configuration(**overrides):
    return {
        "base_url": "https://knowledge.test/api/v1",
        "key_env": "TEST_KNOWLEDGE_API_KEY",
        "timeout_seconds": 8,
        "mode": "agentic",
        "match_count": 6,
        "vector_threshold": 0.2,
        "max_chunk_chars": 1400,
        "max_total_chars": 5000,
        "libraries": {"safety": {"id": "kb-1", "enabled": True}},
        **overrides,
    }


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setenv("AGENT_KNOWLEDGE_CONFIG", "knowledge.test.json")
    monkeypatch.setenv("TEST_KNOWLEDGE_API_KEY", "private-marker")
    path = tmp_path / "knowledge.test.json"
    path.write_text(json.dumps(configuration()), encoding="utf-8")
    return path


def chunk(**overrides):
    return {
        "knowledge_base_id": "kb-1", "knowledge_id": "doc-7", "id": "part-3",
        "knowledge_title": "规程", "content": "A08 停机",
        **overrides,
    }


def search_response(*chunks, **fields):
    return httpx.Response(200, json={"success": True, "data": list(chunks), **fields})


@pytest.fixture
def weknora(monkeypatch):
    """Install a scripted search handler, returning the actual request bodies."""
    def install(*responses):
        requests = []
        pending = iter(responses)

        async def receive(transport, request):
            assert request.method == "POST"
            assert str(request.url) == "https://knowledge.test/api/v1/knowledge-search"
            assert request.headers["X-API-Key"] == "private-marker"
            requests.append(json.loads(request.content))
            response = next(pending)
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
        return requests

    return install
