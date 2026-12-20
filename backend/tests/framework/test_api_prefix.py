import asyncio
import os
import runpy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from unittest.mock import patch

import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

from app.bootstrap import application, create_app
from app.extensions import principal_for
from support.access import TestAccess
from support.runs import model_environment, model_stream, poll_run, replay, with_model


@pytest.mark.parametrize("prefix", ["/api", "/api/agent"])
def test_prefix_enforces_access_only_inside_api(prefix):
    auth = TestAccess()
    router = APIRouter()

    @router.get("/profile")
    async def profile(request: Request):
        return principal_for(request).user_id

    business = replace(application, access=auth.policy, router=router)
    env = {} if prefix == "/api" else {"AGENT_API_PREFIX": prefix}
    with with_model(None, business=business, AGENT_AUTH_MODE="required", **env) as client:
        assert client.get(prefix + "/health").status_code == 200
        assert client.get(prefix + "-other/app").status_code == 404
        if prefix != "/api":
            for method, path in (
                ("GET", "/health"), ("GET", "/app"), ("GET", "/business/profile"),
                ("GET", "/sessions"), ("GET", "/sessions/id"), ("DELETE", "/sessions/id"),
                ("GET", "/sessions/id/events"), ("POST", "/runs"), ("GET", "/runs/id"),
                ("POST", "/runs/id/stop"), ("POST", "/runs/id/retry"),
            ):
                assert client.request(method, "/api" + path).status_code == 404
        assert auth.resolutions == 0
        for path in ("", "/health/extra", "/business", "/business/profile", "/app"):
            assert client.get(prefix + path).status_code == 401

        client.headers.update(auth.headers("alice"))
        assert client.get(prefix + "/app").json()["viewer_key"]
        client.headers["X-Chat-Viewer"] = "stale"
        assert client.get(prefix + "/sessions").status_code == 409
        assert client.get(prefix + "/business-other").status_code == 409
        auth.denied.add(("alice", "agent"))
        assert client.get(prefix + "/app").status_code == 403
        assert client.get(prefix + "/business/profile").json() == "alice"
        auth.denied.add(("alice", "app"))
        assert client.get(prefix + "/business/profile").status_code == 403


@pytest.mark.parametrize("prefix", ["/api", "/api/agent"])
def test_explicit_prefix_serves_run_lifecycle_and_live_events(prefix):
    started = Event()
    retry = Event()

    async def respond(request):
        if not retry.is_set():
            started.set()
            await asyncio.sleep(30)
        return model_stream({"content": "done"}, "stop")

    with model_environment(respond, AGENT_API_PREFIX="/unused") as database, \
            TestClient(create_app(database=database, api_prefix=prefix)) as client:
        assert client.get("/unused/health").status_code == 404
        runs = prefix + "/runs"
        sessions = prefix + "/sessions"
        accepted = client.post(runs, json={"input": "question"})
        assert accepted.status_code == 202
        sid, rid = accepted.json()["session_id"], accepted.json()["run_id"]
        assert client.get(sessions).json()[0]["session_id"] == sid
        path = sessions + "/" + sid
        # Read the cursor after run.started commits so the live feed has no backlog.
        assert started.wait(5)
        cursor = client.get(path).json()["cursor"]
        with ThreadPoolExecutor(1) as pool:
            opened = Event()
            live = pool.submit(replay, client, sid, after=cursor, opened=opened, live=True, prefix=prefix)
            assert opened.wait(5)
            assert client.post(f"{runs}/{rid}/stop").status_code == 202
            frames = live.result()
        assert frames[0] == dict(type="stream.ready", session_id=sid, cursor=cursor,
                                 active_run_id=rid, through=0)
        assert frames[-1]["status"] == "stopped"
        retry.set()
        next_run = client.post(f"{runs}/{rid}/retry")
        assert next_run.status_code == 202
        assert poll_run(client, next_run.json()["run_id"], prefix=prefix)["answer"] == "done"
        assert len(client.get(path).json()["runs"]) == 2
        assert client.delete(path).status_code == 204
        assert client.get(sessions).json() == []


@pytest.mark.parametrize("invalid", ["api", "/api/", "/api agent"])
def test_invalid_prefix_fails_during_assembly(monkeypatch, invalid):
    monkeypatch.setenv("AGENT_API_PREFIX", invalid)
    with pytest.raises(ValueError, match="AGENT_API_PREFIX"):
        create_app()
    monkeypatch.delenv("AGENT_API_PREFIX")
    with pytest.raises(ValueError, match="AGENT_API_PREFIX"):
        create_app(api_prefix=invalid)


def test_browser_service_without_frontend_tracks_custom_api_requests(tmp_path):
    with patch.dict(os.environ, AGENT_API_PREFIX="/api/agent", AGENT_AUTH_MODE="required",
                    BROWSER_TEST_RESULTS_DIR=str(tmp_path), BROWSER_TEST_POSTGRESQL_URL=""):
        app = runpy.run_module("browser_service")["app"]
        with TestClient(app) as client:
            assert len(list(tmp_path.glob("browser-*"))) == 1
            assert client.get("/").status_code == 404
            assert client.get("/api/health").status_code == 404
            assert client.get("/api/agent/health").status_code == 200
            question = client.post("/model/stream?count=1&interval=10").json()
            client.post("/model/stream/start?rid=sample").raise_for_status()
            payload = {"messages": [{"role": "user", "content": question}]}
            client.post("/model/chat/completions", json=payload).raise_for_status()
            assert client.get("/api/agent/sessions/missing").status_code == 404
            assert client.get("/model/stream").json()["stats"]["snapshots"] == 1
        assert not list(tmp_path.iterdir())
