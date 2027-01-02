"""Offline end-to-end verification script for the 4-source equipment integration example.

Run from repository root:
    .\\backend\\.venv\\Scripts\\python.exe -X utf8 examples\\equipment-integration\\verify.py

Or from backend/:
    .\\.venv\\Scripts\\python.exe -X utf8 ..\\examples\\equipment-integration\\verify.py
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

EXAMPLE_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXAMPLE_DIR.parents[1]
BACKEND_DIR = REPO_ROOT / "backend"

for entry in (str(EXAMPLE_DIR), str(BACKEND_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


def _check_static_imports() -> None:
    """Verify all example files import framework symbols ONLY from app.extensions."""
    py_files = sorted(EXAMPLE_DIR.rglob("*.py"))
    assert py_files, "Expected example Python files"

    violations: list[str] = []
    for path in py_files:
        rel = path.relative_to(EXAMPLE_DIR).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=rel)
        allowed_roots = (
            ("app.extensions", "app.main", "app.business")
            if rel == "verify.py"
            else ("app.extensions",)
        )
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                targets = [node.module]
            for target in targets:
                if target == "app.framework" or target.startswith("app.framework."):
                    violations.append(f"{rel}:{node.lineno} forbidden framework import -> {target}")
                elif target == "app" or target.startswith("app."):
                    if not any(target == root or target.startswith(root + ".") for root in allowed_roots):
                        violations.append(f"{rel}:{node.lineno} disallowed app import -> {target}")
    assert not violations, "Import boundary violations:\n" + "\n".join(violations)


def _sse_payload(delta: dict[str, Any], finish_reason: str | None) -> bytes:
    chunk = {
        "id": "demo-chatcmpl",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "demo-offline-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    body = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
    if finish_reason is not None:
        body += "data: [DONE]\n\n"
    return body.encode("utf-8")


def _discover_reply(*tool_names: str) -> bytes:
    calls = [
        {
            "index": idx,
            "id": f"discover-{idx}",
            "type": "function",
            "function": {
                "name": "discover_capabilities",
                "arguments": json.dumps({"mode": "find", "kind": "tool", "query": name}),
            },
        }
        for idx, name in enumerate(tool_names)
    ]
    return _sse_payload({"role": "assistant", "tool_calls": calls}, "tool_calls")


def _tool_call_reply(call_id: str, name: str, arguments: dict[str, Any]) -> bytes:
    return _sse_payload(
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "index": 0,
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(arguments, ensure_ascii=False),
                    },
                }
            ],
        },
        "tool_calls",
    )


def _final_reply(text: str = "已完成设备巡检查询。") -> bytes:
    return _sse_payload({"role": "assistant", "content": text}, "stop")


class _OfflineOpenAIServer:
    """Tiny local loopback OpenAI SSE server for 100% offline scripted runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._script: deque[bytes] = deque()
        self.tool_messages: list[str] = []
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return None

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8"))
                with server_ref._lock:
                    for message in payload.get("messages", ()):
                        if message.get("role") == "tool":
                            content = message.get("content", "")
                            if isinstance(content, str):
                                server_ref.tool_messages.append(content)
                    body = server_ref._script.popleft() if server_ref._script else _final_reply()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=3.0)

    def enqueue(self, *responses: bytes) -> None:
        with self._lock:
            self._script.clear()
            self.tool_messages.clear()
            self._script.extend(responses)

    def latest_tool_messages(self) -> list[str]:
        with self._lock:
            return list(self.tool_messages)


def _wait_run(client: Any, run_id: str, *, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/runs/{run_id}")
        resp.raise_for_status()
        data = resp.json()
        if data["status"] not in ("accepted", "running", "stopping"):
            return data
        time.sleep(0.02)
    raise AssertionError(f"Run {run_id} did not terminate within {timeout}s")


def _wait_confirmation(client: Any, run_id: str, *, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/runs/{run_id}")
        resp.raise_for_status()
        data = resp.json()
        pending = data.get("pending_confirmation")
        if pending is not None:
            return pending
        if data["status"] not in ("accepted", "running"):
            raise AssertionError(f"Run {run_id} ended before confirmation: {data}")
        time.sleep(0.02)
    raise AssertionError(f"No pending confirmation for run {run_id}")


def _read_sqlite_rows(db_path: Path, table: str) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _configure_offline_env(workspace: Path, model_base_url: str) -> None:
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["APP_ENV"] = "local"
    os.environ["AGENT_AUTH_MODE"] = "development"
    for key in (
        "POSTGRESQL_DATABASE_URL",
        "APP_ENV_FILE",
        "AGENT_BRIDGE_ENABLED",
        "AGENT_LIGHT_ENABLED",
        "DATABASE_TARGET_FILE",
    ):
        os.environ.pop(key, None)
    os.environ["DATABASE_TYPE"] = "sqlite"
    os.environ["AGENT_API_PREFIX"] = "/api"
    os.environ["AGENT_MCP_SERVICE_ENABLED"] = "false"
    os.environ["AGENT_MCP_NACOS_ENABLED"] = "false"
    os.environ["AGENT_STATIC_MCP_FILE"] = ""
    os.environ["NACOS_MCP_POLICY_DATA_ID"] = ""
    os.environ["AGENT_KNOWLEDGE_CONFIG"] = ""
    os.environ["AGENT_SKILLS_DIR"] = ""
    os.environ["MODEL_GENERATION_PARAMS"] = ""
    os.environ["MODEL_MAX_TOKENS_FIELD"] = ""
    os.environ["OPENAI_MODEL"] = "demo-offline-model"
    os.environ["OPENAI_API_KEY"] = "demo-offline-key"
    os.environ["OPENAI_BASE_URL"] = model_base_url
    os.environ["AGENT_WORKSPACE_DIR"] = str(workspace)
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    for proxy_key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(proxy_key, None)


def _sign_delegation_jwt(
    *,
    secret: str,
    aud: str,
    sub: str,
    app_id: str,
    scopes: list[str],
    iss: str = "agent-service-template",
    sub_type: str = "user",
) -> str:
    import jwt

    now = int(time.time())
    return jwt.encode(
        {
            "typ": "delegation",
            "iss": iss,
            "aud": aud,
            "sub": sub,
            "sub_type": sub_type,
            "app": app_id,
            "scope": scopes,
            "iat": now - 5,
            "exp": now + 120,
        },
        secret,
        algorithm="HS256",
    )


def _sign_confirmation_jwt(
    *,
    secret: str,
    aud: str,
    sub: str,
    app_id: str,
    tool: str,
    operation_id: str,
    arguments: dict[str, Any],
    jti: str,
    iss: str = "agent-service-template",
) -> str:
    import jwt

    canonical = json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    now = int(time.time())
    return jwt.encode(
        {
            "typ": "confirmation",
            "iss": iss,
            "aud": aud,
            "sub": sub,
            "app": app_id,
            "tool": tool,
            "operation_id": operation_id,
            "args_digest": digest,
            "jti": jti,
            "decision": "approved",
            "iat": now - 5,
            "exp": now + 120,
        },
        secret,
        algorithm="HS256",
    )


async def _verify_embedded_mcp_loopback(
    *,
    build_equipment_application: Any,
    dataset_cls: Any,
    create_app: Any,
    model_base_url: str,
) -> None:
    """Check 8: Offline embedded /mcp exposure, plant-scope isolation, confirmed write & receipts."""
    import httpx2
    import uvicorn
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    service_name = "equipment-assistant"
    bearer = "demo-mcp-bearer-token-0123456789"
    secret = "demo-mcp-delegation-secret-0123456789"

    with tempfile.TemporaryDirectory(prefix="equipment-mcp-verify-") as mcp_tmp:
        mcp_workspace = Path(mcp_tmp)
        _configure_offline_env(mcp_workspace, model_base_url)
        mcp_env_overrides = {
            "AGENT_MCP_SERVICE_ENABLED": "true",
            "AGENT_MCP_SERVICE_NAME": service_name,
            "AGENT_MCP_BEARER_TOKEN": bearer,
            "AGENT_MCP_DELEGATION_SECRET": secret,
            "AGENT_MCP_ALLOWED_ISSUERS": "agent-service-template",
            "AGENT_MCP_ALLOWED_HOSTS": "127.0.0.1,127.0.0.1:*,localhost,localhost:*",
            "AGENT_MCP_ALLOWED_ORIGINS": "http://127.0.0.1,http://127.0.0.1:*",
        }
        previous_env = {key: os.environ.get(key) for key in mcp_env_overrides}
        os.environ.update(mcp_env_overrides)
        try:
            mcp_dataset = dataset_cls()
            mcp_business = build_equipment_application(dataset=mcp_dataset)
            assert mcp_business.exposed_mcp_tools, "Expected exposed_mcp_tools on equipment example BusinessApp"
            assert mcp_business.mcp_receipt_provider is not None, "Expected mcp_receipt_provider on equipment example"

            mcp_fastapi_app = create_app(business=mcp_business)
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            sock.listen(64)
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(mcp_fastapi_app, host="127.0.0.1", port=port, log_level="warning"))
            server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

            async def _serve() -> None:
                try:
                    await server.serve(sockets=[sock])
                finally:
                    sock.close()

            serve_task = asyncio.create_task(_serve())
            deadline = time.monotonic() + 10.0
            while not server.started:
                if serve_task.done():
                    serve_task.result()
                if time.monotonic() > deadline:
                    raise TimeoutError("Embedded /mcp verification server did not start in time")
                await asyncio.sleep(0.02)

            try:
                base_url = f"http://127.0.0.1:{port}"
                async with httpx2.AsyncClient(trust_env=False) as probe_http:
                    health_resp = await probe_http.get(f"{base_url}/api/health")
                    assert health_resp.status_code == 200, health_resp.text
                    health_json = health_resp.json()
                    assert health_json["mcp_service"] == {
                        "enabled": True,
                        "ready": True,
                        "nacos_status": "disabled",
                    }, health_json

                mcp_headers = {
                    "Authorization": f"Bearer {bearer}",
                    "Origin": base_url,
                }
                async with httpx2.AsyncClient(headers=mcp_headers, trust_env=False) as mcp_http:
                    async with Client(
                        streamable_http_client(f"{base_url}/mcp", http_client=mcp_http),
                        mode="auto",
                    ) as mcp_client:
                        listed = await mcp_client.list_tools()
                        tools_by_name = {tool.name: tool for tool in listed.tools}
                        assert set(tools_by_name) == {
                            "get_equipment_status",
                            "list_equipment_alarms",
                            "acknowledge_equipment_alarm",
                            "get_operation_receipt",
                        }, set(tools_by_name)
                        ack_props = tools_by_name["acknowledge_equipment_alarm"].input_schema.get("properties", {})
                        assert "client" not in ack_props, ack_props

                        alice_app_a = _sign_delegation_jwt(
                            secret=secret,
                            aud=service_name,
                            sub="alice",
                            app_id="caller-app-a",
                            scopes=["equipment.read", "equipment.write"],
                        )
                        bob_app_a = _sign_delegation_jwt(
                            secret=secret,
                            aud=service_name,
                            sub="bob",
                            app_id="caller-app-a",
                            scopes=["equipment.read", "equipment.write"],
                        )
                        alice_app_b = _sign_delegation_jwt(
                            secret=secret,
                            aud=service_name,
                            sub="alice",
                            app_id="caller-app-b",
                            scopes=["equipment.read", "equipment.write"],
                        )

                        # 8a. Two-user plant-scope isolation over /mcp
                        alice_ok = await mcp_client.session.call_tool(
                            "get_equipment_status",
                            {"device_id": "EQ-101", "mode": "http"},
                            meta={"app/delegation": alice_app_a, "app/run_id": "mcp-run-1", "app/invocation_id": "inv-1"},
                        )
                        assert alice_ok.is_error is False, alice_ok
                        assert alice_ok.structured_content["device_id"] == "EQ-101"
                        assert alice_ok.structured_content["site_id"] == "FAB-A"
                        assert len(alice_ok.structured_content["result_meta"]["request_id"]) == 32

                        alice_alarms_ok = await mcp_client.session.call_tool(
                            "list_equipment_alarms",
                            {"site_id": "FAB-A", "mode": "query", "limit": 10},
                            meta={"app/delegation": alice_app_a, "app/run_id": "mcp-run-1", "app/invocation_id": "inv-2"},
                        )
                        assert alice_alarms_ok.is_error is False, alice_alarms_ok
                        assert alice_alarms_ok.structured_content["count"] == 6

                        alice_denied_dev = await mcp_client.session.call_tool(
                            "get_equipment_status",
                            {"device_id": "EQ-201", "mode": "http"},
                            meta={"app/delegation": alice_app_a, "app/run_id": "mcp-run-1", "app/invocation_id": "inv-3"},
                        )
                        assert alice_denied_dev.is_error is True, alice_denied_dev
                        assert alice_denied_dev.meta["app/tool_error"]["code"] == "ACCESS_DENIED"
                        assert alice_denied_dev.meta["app/tool_error"]["execution_state"] == "not_sent"

                        alice_denied_alarms = await mcp_client.session.call_tool(
                            "list_equipment_alarms",
                            {"site_id": "FAB-B", "mode": "http", "limit": 10},
                            meta={"app/delegation": alice_app_a, "app/run_id": "mcp-run-1", "app/invocation_id": "inv-4"},
                        )
                        assert alice_denied_alarms.is_error is True, alice_denied_alarms
                        assert alice_denied_alarms.meta["app/tool_error"]["code"] == "ACCESS_DENIED"
                        assert alice_denied_alarms.meta["app/tool_error"]["execution_state"] == "not_sent"

                        bob_ok = await mcp_client.session.call_tool(
                            "get_equipment_status",
                            {"device_id": "EQ-201", "mode": "http"},
                            meta={"app/delegation": bob_app_a, "app/run_id": "mcp-run-2", "app/invocation_id": "inv-5"},
                        )
                        assert bob_ok.is_error is False, bob_ok
                        assert bob_ok.structured_content["device_id"] == "EQ-201"
                        assert bob_ok.structured_content["site_id"] == "FAB-B"

                        bob_denied = await mcp_client.session.call_tool(
                            "get_equipment_status",
                            {"device_id": "EQ-101", "mode": "http"},
                            meta={"app/delegation": bob_app_a, "app/run_id": "mcp-run-2", "app/invocation_id": "inv-6"},
                        )
                        assert bob_denied.is_error is True, bob_denied
                        assert bob_denied.meta["app/tool_error"]["code"] == "ACCESS_DENIED"
                        assert bob_denied.meta["app/tool_error"]["execution_state"] == "not_sent"

                        # 8b. Confirmed write over /mcp + single-use confirmation JTI replay defense
                        ack_args = {"alarm_id": "ALM-1003", "reason": "跨服务巡检已复位"}
                        ack_op_id = "op-mcp-ack-1003"
                        alice_conf = _sign_confirmation_jwt(
                            secret=secret,
                            aud=service_name,
                            sub="alice",
                            app_id="caller-app-a",
                            tool="acknowledge_equipment_alarm",
                            operation_id=ack_op_id,
                            arguments=ack_args,
                            jti="jti-mcp-ack-1003",
                        )
                        ack_res = await mcp_client.session.call_tool(
                            "acknowledge_equipment_alarm",
                            ack_args,
                            meta={
                                "app/delegation": alice_app_a,
                                "app/operation_id": ack_op_id,
                                "app/confirmation": alice_conf,
                                "app/run_id": "mcp-run-3",
                                "app/invocation_id": "inv-7",
                            },
                        )
                        assert ack_res.is_error is False, ack_res
                        assert ack_res.structured_content["alarm_id"] == "ALM-1003"
                        assert ack_res.structured_content["operation_id"] == ack_op_id
                        assert ack_res.structured_content["acknowledged_by"] == "alice"

                        # Replay of the exact same confirmation JWT must be rejected with CONFIRMATION_INVALID
                        replay_res = await mcp_client.session.call_tool(
                            "acknowledge_equipment_alarm",
                            ack_args,
                            meta={
                                "app/delegation": alice_app_a,
                                "app/operation_id": ack_op_id,
                                "app/confirmation": alice_conf,
                                "app/run_id": "mcp-run-3",
                                "app/invocation_id": "inv-8",
                            },
                        )
                        assert replay_res.is_error is True, replay_res
                        assert replay_res.meta["app/tool_error"]["code"] == "CONFIRMATION_INVALID"
                        assert replay_res.meta["app/tool_error"]["execution_state"] == "not_sent"

                        # Cross-plant write by bob on FAB-A alarm must be denied before upstream write
                        bob_write_args = {"alarm_id": "ALM-1004", "reason": "越权厂区尝试"}
                        bob_conf = _sign_confirmation_jwt(
                            secret=secret,
                            aud=service_name,
                            sub="bob",
                            app_id="caller-app-a",
                            tool="acknowledge_equipment_alarm",
                            operation_id="op-mcp-bob-cross-site",
                            arguments=bob_write_args,
                            jti="jti-mcp-bob-cross-site",
                        )
                        bob_write_denied = await mcp_client.session.call_tool(
                            "acknowledge_equipment_alarm",
                            bob_write_args,
                            meta={
                                "app/delegation": bob_app_a,
                                "app/operation_id": "op-mcp-bob-cross-site",
                                "app/confirmation": bob_conf,
                                "app/run_id": "mcp-run-4",
                                "app/invocation_id": "inv-9",
                            },
                        )
                        assert bob_write_denied.is_error is True, bob_write_denied
                        assert bob_write_denied.meta["app/tool_error"]["code"] == "ACCESS_DENIED"
                        assert bob_write_denied.meta["app/tool_error"]["execution_state"] == "not_sent"
                        assert mcp_dataset.get_alarm("ALM-1004").acknowledged is False

                        # 8c. get_operation_receipt strict 4-tuple (app, subject_kind, subject_id, operation_id) isolation
                        owner_receipt = await mcp_client.session.call_tool(
                            "get_operation_receipt",
                            {"operation_id": ack_op_id},
                            meta={"app/delegation": alice_app_a, "app/run_id": "mcp-run-3", "app/invocation_id": "inv-10"},
                        )
                        assert owner_receipt.is_error is False, owner_receipt
                        assert owner_receipt.structured_content["found"] is True
                        receipt_data = owner_receipt.structured_content["receipt"]
                        assert receipt_data["operation_id"] == ack_op_id
                        assert receipt_data["execution_state"] == "completed"
                        recorded_dt = datetime.fromisoformat(receipt_data["recorded_at"])
                        assert recorded_dt.tzinfo is not None and recorded_dt.utcoffset() is not None
                        assert owner_receipt.structured_content["result_meta"]["sources"][0]["code"] == "mes_http"

                        # Different user in same app -> found=False, receipt=None
                        other_user_receipt = await mcp_client.session.call_tool(
                            "get_operation_receipt",
                            {"operation_id": ack_op_id},
                            meta={"app/delegation": bob_app_a, "app/run_id": "mcp-run-4", "app/invocation_id": "inv-11"},
                        )
                        assert other_user_receipt.is_error is False, other_user_receipt
                        assert other_user_receipt.structured_content["found"] is False
                        assert other_user_receipt.structured_content["receipt"] is None

                        # Same user in different app -> found=False, receipt=None
                        other_app_receipt = await mcp_client.session.call_tool(
                            "get_operation_receipt",
                            {"operation_id": ack_op_id},
                            meta={"app/delegation": alice_app_b, "app/run_id": "mcp-run-5", "app/invocation_id": "inv-12"},
                        )
                        assert other_app_receipt.is_error is False, other_app_receipt
                        assert other_app_receipt.structured_content["found"] is False
                        assert other_app_receipt.structured_content["receipt"] is None

                        # Missing operation_id -> found=False, receipt=None
                        missing_receipt = await mcp_client.session.call_tool(
                            "get_operation_receipt",
                            {"operation_id": "op-missing-999"},
                            meta={"app/delegation": alice_app_a, "app/run_id": "mcp-run-3", "app/invocation_id": "inv-13"},
                        )
                        assert missing_receipt.is_error is False, missing_receipt
                        assert missing_receipt.structured_content["found"] is False
                        assert missing_receipt.structured_content["receipt"] is None
            finally:
                server.should_exit = True
                await serve_task

            mcp_db_path = mcp_workspace / ".storage" / "agent.sqlite3"
            mcp_audits = _read_sqlite_rows(mcp_db_path, "log_tool_audit")
            inbound_audits = [row for row in mcp_audits if row["source"] == "mcp_inbound"]
            assert len(inbound_audits) >= 10, inbound_audits
            jti_rows = _read_sqlite_rows(mcp_db_path, "t_mcp_confirmation_jti")
            assert any(row["jti"] == "jti-mcp-ack-1003" for row in jti_rows), jti_rows
        finally:
            for key, value in previous_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def main() -> None:
    # Check 7a: Static AST import purity across all example files
    _check_static_imports()
    print("[PASS] 7a. Static import boundary check (only app.extensions; zero app.framework.*)")

    llm = _OfflineOpenAIServer()
    llm.start()
    try:
        with tempfile.TemporaryDirectory(prefix="equipment-verify-") as tmp:
            workspace = Path(tmp)
            _configure_offline_env(workspace, llm.base_url)

            from fastapi.testclient import TestClient
            from app.business import application as default_application
            from app.main import create_app

            # Check 7b: Default backend/app/business/agent.py remains pure
            assert default_application.resources is None, "Default app must not register example resources"
            assert default_application.local_tools == (), "Default app must not register example tools"
            assert default_application.router is None, "Default app must not register example router"
            assert default_application.exposed_mcp_tools == (), "Default app must not expose example MCP tools"
            assert default_application.mcp_receipt_provider is None, "Default app must not register MCP receipt provider"
            assert default_application.mcp_delegation_verifier is None, "Default app must not register MCP verifier"
            print("[PASS] 7b. Default backend/app/business/agent.py purity verified")

            from application import build_equipment_application
            from integrations import resources as eq_resources
            from integrations.mock.data import MockEquipmentDataset
            from tools import equipment_tools, routes as eq_routes

            # Observe exact managed resource object IDs resolved by Agent tools vs business routes
            tool_resource_ids: dict[str, set[int]] = {name: set() for name in eq_resources.RESOURCE_NAMES.values()}
            route_resource_ids: dict[str, set[int]] = {name: set() for name in eq_resources.RESOURCE_NAMES.values()}
            original_resolve = eq_resources.resolve_gateway

            def _spied_resolve(mode, *, getter=None):
                res_name = eq_resources.RESOURCE_NAMES[mode]
                if getter is None:
                    actual_getter = eq_resources.current_resource
                    bucket = tool_resource_ids
                else:
                    actual_getter = getter
                    bucket = route_resource_ids

                def recording_getter(name: str) -> Any:
                    obj = actual_getter(name)
                    bucket[name].add(id(obj))
                    return obj

                return original_resolve(mode, getter=recording_getter)

            equipment_tools.resolve_gateway = _spied_resolve  # type: ignore[assignment]
            eq_routes.resolve_gateway = _spied_resolve  # type: ignore[assignment]

            dataset = MockEquipmentDataset()
            demo_app = build_equipment_application(
                dataset=dataset,
                sync_workers=1,
                sync_queue_max_size=0,
                sync_timeout_seconds=0.15,
            )
            fastapi_app = create_app(business=demo_app)
            db_path = workspace / ".storage" / "agent.sqlite3"

            with TestClient(fastapi_app) as client:
                # Health check with required + optional/disabled resources
                health = client.get("/api/health")
                assert health.status_code == 200, health.text
                health_body = health.json()
                assert health_body["status"] == "ok", health_body
                assert health_body["resources"] == {
                    "equipment.http": "ready",
                    "equipment.async_sdk": "ready",
                    "equipment.sync_sdk": "ready",
                    "equipment.query": "ready",
                    "equipment.optional_archive": "disabled",
                }, health_body

                # Check 1: All 4 data-source modes through shared EquipmentGateway & Agent tools
                expected_sources = {
                    "http": "mes_http",
                    "async_sdk": "fdc_async_sdk",
                    "sync_sdk": "plc_sync_sdk",
                    "query": "dw_readonly_query",
                }
                for mode, source_code in expected_sources.items():
                    llm.enqueue(
                        _discover_reply("get_equipment_status", "list_equipment_alarms"),
                        _tool_call_reply(f"status-{mode}", "get_equipment_status", {"device_id": "EQ-101", "mode": mode}),
                        _tool_call_reply(f"alarms-{mode}", "list_equipment_alarms", {"site_id": "FAB-A", "mode": mode, "limit": 20}),
                        _final_reply(f"已完成 {mode} 数据源查询。"),
                    )
                    run_id = client.post("/api/runs", json={"input": f"检查 EQ-101 ({mode})"}).json()["run_id"]
                    run = _wait_run(client, run_id)
                    assert run["status"] == "completed", (mode, run)
                    tool_outputs = {entry["name"]: entry["output"] for entry in run["tools"]}

                    status_out = tool_outputs["get_equipment_status"]
                    assert status_out["device_id"] == "EQ-101", status_out
                    assert status_out["result_meta"]["sources"][0]["code"] == source_code, status_out
                    assert status_out["result_meta"]["data_time"] is not None, status_out
                    assert len(status_out["result_meta"]["request_id"]) == 32, status_out

                    alarms_out = tool_outputs["list_equipment_alarms"]
                    assert alarms_out["count"] == 6, alarms_out
                    assert alarms_out["total"] == 6, alarms_out
                    assert alarms_out["truncated"] is False, alarms_out
                    assert alarms_out["truncation_reason"] is None, alarms_out
                    assert alarms_out["result_meta"]["sources"][0]["code"] == source_code, alarms_out
                    assert len(alarms_out["result_meta"]["request_id"]) == 32, alarms_out

                # Verify audit rows captured request_id and HTTP correlation headers propagated
                audits = _read_sqlite_rows(db_path, "log_tool_audit")
                status_audits = [r for r in audits if r["tool_name"] == "get_equipment_status" and r["outcome"] == "success"]
                assert len(status_audits) == 4, status_audits
                assert all(r["request_id"] and len(r["request_id"]) == 32 for r in status_audits)
                assert dataset.observed_correlation_headers, "Expected X-Agent-Run-ID/X-Agent-Invocation-ID on HTTP calls"
                assert all(h["run_id"] and h["invocation_id"] for h in dataset.observed_correlation_headers)
                print("[PASS] 1. All 4 data-source modes (http, async_sdk, sync_sdk, query) + ResultMeta/ListResult verified")

                # Check 2: Ownership / scope denial (QUERY_SCOPE_DENIED -> denied / access_denied)
                llm.enqueue(
                    _discover_reply("get_equipment_status", "list_equipment_alarms"),
                    _tool_call_reply("deny-dev", "get_equipment_status", {"device_id": "EQ-201", "mode": "http"}),
                    _tool_call_reply("deny-alm", "list_equipment_alarms", {"site_id": "FAB-B", "mode": "query"}),
                    _final_reply("无权查看目标厂区数据。"),
                )
                run_id = client.post("/api/runs", json={"input": "查看 FAB-B 的设备 EQ-201"}).json()["run_id"]
                run = _wait_run(client, run_id)
                assert run["status"] == "completed", run
                denied_feedback = "\n".join(llm.latest_tool_messages())
                assert "无权访问目标厂区" in denied_feedback, denied_feedback
                audits = _read_sqlite_rows(db_path, "log_tool_audit")
                denied_rows = [r for r in audits if r["reason"] == "access_denied"]
                assert len(denied_rows) == 2, denied_rows
                assert all(
                    r["authorization"] == "denied"
                    and r["upstream_state"] == "not_sent"
                    and r["outcome"] == "not_executed"
                    for r in denied_rows
                ), denied_rows

                # Also verify cross-site write denial on async_sdk and sync_sdk adapters
                # and URL path escaping in HttpEquipmentAdapter.
                from app.extensions import BusinessError, DependencyError, DependencyErrorCode, UpstreamExecutionState

                async def _check_adapter_guards() -> None:
                    for sdk_mode in ("async_sdk", "sync_sdk"):
                        gateway = original_resolve(
                            sdk_mode,
                            getter=client.app.state.resources.get,
                        )
                        try:
                            await gateway.acknowledge_alarm(
                                alarm_id="ALM-2001",
                                operator="alice",
                                reason="cross-site attempt",
                                operation_id=f"op-cross-{sdk_mode}",
                                allowed_sites=frozenset({"FAB-A"}),
                            )
                        except DependencyError as err:
                            assert err.code is DependencyErrorCode.QUERY_SCOPE_DENIED, (sdk_mode, err)
                            assert err.execution_state is UpstreamExecutionState.NOT_SENT, (sdk_mode, err)
                        else:
                            raise AssertionError(f"{sdk_mode} allowed cross-site alarm acknowledgement")
                        assert dataset.get_alarm("ALM-2001").acknowledged is False, sdk_mode

                    http_gw = original_resolve("http", getter=client.app.state.resources.get)
                    try:
                        await http_gw.get_device_status("EQ/101", allowed_sites=frozenset({"FAB-A"}))
                    except BusinessError as err:
                        assert err.business_code == "EQUIPMENT_NOT_FOUND", err
                    else:
                        raise AssertionError("Expected EQUIPMENT_NOT_FOUND for escaped non-existent device_id")

                asyncio.run(_check_adapter_guards())
                print("[PASS] 2. Ownership/scope denial (read + SDK write) & HTTP path escaping verified")

                # Check 3: QueryLimits truncate & reject
                llm.enqueue(
                    _discover_reply("list_equipment_alarms"),
                    _tool_call_reply(
                        "q-trunc",
                        "list_equipment_alarms",
                        {"site_id": "FAB-A", "mode": "query", "limit": 2, "overflow_mode": "truncate"},
                    ),
                    _tool_call_reply(
                        "q-reject",
                        "list_equipment_alarms",
                        {"site_id": "FAB-A", "mode": "query", "limit": 2, "overflow_mode": "reject"},
                    ),
                    _final_reply("已完成超限裁剪与超限拒绝验证。"),
                )
                run_id = client.post("/api/runs", json={"input": "测试告警条数上限"}).json()["run_id"]
                run = _wait_run(client, run_id)
                assert run["status"] == "completed", run
                trunc_outputs = [e["output"] for e in run["tools"] if e["name"] == "list_equipment_alarms" and isinstance(e.get("output"), dict)]
                assert trunc_outputs, run["tools"]
                trunc_out = trunc_outputs[0]
                assert trunc_out["count"] == 2 and len(trunc_out["items"]) == 2, trunc_out
                assert trunc_out["total"] == 6, trunc_out
                assert trunc_out["truncated"] is True, trunc_out
                assert trunc_out["truncation_reason"] == "row_limit", trunc_out
                audits = _read_sqlite_rows(db_path, "log_tool_audit")
                limit_rows = [r for r in audits if r["reason"] == "limit_exceeded"]
                assert len(limit_rows) == 1, limit_rows
                print("[PASS] 3. QueryLimits truncate (ListResult) & reject (QUERY_LIMIT_EXCEEDED -> limit_exceeded) verified")

                # Check 4: Slow blocking SDK timeout isolation & late thread holding concurrency slot
                dataset.reset_slow_gate()
                llm.enqueue(
                    _discover_reply("get_equipment_status"),
                    _tool_call_reply("slow-sdk", "get_equipment_status", {"device_id": "EQ-SLOW", "mode": "sync_sdk"}),
                    _final_reply("同步 SDK 超时，未自动重试。"),
                )
                run_id = client.post("/api/runs", json={"input": "查询慢设备 EQ-SLOW"}).json()["run_id"]
                run = _wait_run(client, run_id)
                assert run["status"] == "completed", run
                slow_feedback = "\n".join(llm.latest_tool_messages())
                assert "执行结果未知，请勿自动重试。" in slow_feedback, slow_feedback
                audits = _read_sqlite_rows(db_path, "log_tool_audit")
                timeout_rows = [r for r in audits if r["reason"] == "dependency_timeout"]
                assert len(timeout_rows) == 1, timeout_rows
                assert timeout_rows[0]["upstream_state"] == "unknown", timeout_rows[0]

                # While late worker thread is still blocked, concurrency slot MUST remain occupied!
                assert dataset.slow_sdk_started.is_set() and not dataset.slow_sdk_finished.is_set()
                busy_resp = client.get("/api/business/equipment/EQ-101", params={"mode": "sync_sdk"})
                assert busy_resp.status_code == 503, busy_resp.text
                assert busy_resp.json()["code"] == "CONCURRENCY_EXCEEDED", busy_resp.json()

                # Release the slow worker thread and confirm slot recovers cleanly
                dataset.slow_sdk_gate.set()
                assert dataset.slow_sdk_finished.wait(timeout=3.0), "Slow blocking thread did not exit"
                recovered = None
                for _ in range(30):
                    recovered = client.get("/api/business/equipment/EQ-101", params={"mode": "sync_sdk"})
                    if recovered.status_code == 200:
                        break
                    time.sleep(0.02)
                assert recovered is not None and recovered.status_code == 200, recovered.text if recovered else None
                print("[PASS] 4. Slow blocking SDK timeout isolation & late-thread slot retention verified")

                # Check 5a: Write operation confirmation -> execute -> return receipt
                llm.enqueue(
                    _discover_reply("acknowledge_equipment_alarm"),
                    _tool_call_reply(
                        "ack-1",
                        "acknowledge_equipment_alarm",
                        {"alarm_id": "ALM-1001", "reason": "现场复检已复位"},
                    ),
                    _final_reply("告警 ALM-1001 已确认。"),
                )
                run_id = client.post("/api/runs", json={"input": "确认告警 ALM-1001"}).json()["run_id"]
                pending = _wait_confirmation(client, run_id)
                assert "ALM-1001" in json.dumps(pending, ensure_ascii=False), pending
                approve = client.post(
                    f"/api/runs/{run_id}/confirmations/{pending['confirmation_id']}",
                    json={"decision": "approve"},
                )
                assert approve.status_code == 200, approve.text
                run = _wait_run(client, run_id)
                assert run["status"] == "completed", run
                ack_out = [e["output"] for e in run["tools"] if e["name"] == "acknowledge_equipment_alarm"][0]
                assert ack_out["alarm_id"] == "ALM-1001", ack_out
                assert ack_out["operation_id"], ack_out
                assert len(ack_out["result_meta"]["request_id"]) == 32, ack_out

                # Check 5b: Write operation confirmation -> ambiguous timeout -> upstream receipt reconciliation
                dataset.arm_timeout_fault("ALM-1002")
                llm.enqueue(
                    _discover_reply("acknowledge_equipment_alarm"),
                    _tool_call_reply(
                        "ack-2",
                        "acknowledge_equipment_alarm",
                        {"alarm_id": "ALM-1002", "reason": "超时回执核对验证"},
                    ),
                    _final_reply("告警 ALM-1002 已通过上游回执核对确认完成。"),
                )
                run_id = client.post("/api/runs", json={"input": "确认告警 ALM-1002"}).json()["run_id"]
                pending2 = _wait_confirmation(client, run_id)
                approve2 = client.post(
                    f"/api/runs/{run_id}/confirmations/{pending2['confirmation_id']}",
                    json={"decision": "approve"},
                )
                assert approve2.status_code == 200, approve2.text
                run2 = _wait_run(client, run_id)
                assert run2["status"] == "completed", run2
                ack2_out = [e["output"] for e in run2["tools"] if e["name"] == "acknowledge_equipment_alarm"][0]
                assert ack2_out["alarm_id"] == "ALM-1002", ack2_out
                assert ack2_out["reconciled"] is True, ack2_out

                write_rows = _read_sqlite_rows(db_path, "t_write_operation")
                assert len(write_rows) == 2 and all(r["state"] == "completed" for r in write_rows), write_rows
                conf_rows = _read_sqlite_rows(db_path, "t_tool_confirmation")
                assert len(conf_rows) == 2 and all(r["execution"] == "completed" for r in conf_rows), conf_rows
                audits = _read_sqlite_rows(db_path, "log_tool_audit")
                receipt_rows = [r for r in audits if r["tool_name"] == "lookup_receipt"]
                assert len(receipt_rows) == 1 and receipt_rows[0]["evidence_source"] == "receipt", receipt_rows
                assert ack2_out["result_meta"]["request_id"] == receipt_rows[0]["request_id"], (ack2_out["result_meta"], receipt_rows[0])
                print("[PASS] 5. Write confirmation + return receipt + timeout upstream receipt reconciliation verified")

                # Check 6: Ordinary business route shares exact same managed resource instances with Agent tools
                for mode in ("http", "async_sdk", "sync_sdk", "query"):
                    resp = client.get("/api/business/equipment/EQ-101", params={"mode": mode})
                    assert resp.status_code == 200, (mode, resp.text)
                    body = resp.json()
                    assert body["device_id"] == "EQ-101" and body["source_code"] == expected_sources[mode], body

                alarms_resp = client.get(
                    "/api/business/equipment/alarms",
                    params={"site_id": "FAB-A", "mode": "http", "limit": 10},
                )
                assert alarms_resp.status_code == 200, alarms_resp.text
                alarm_map = {item["alarm_id"]: item for item in alarms_resp.json()["items"]}
                assert alarm_map["ALM-1001"]["acknowledged"] is True, alarm_map["ALM-1001"]
                assert alarm_map["ALM-1002"]["acknowledged"] is True, alarm_map["ALM-1002"]

                # Confirm exact object identity shared between Agent tools and business routes
                for res_name in ("equipment.http", "equipment.async_sdk", "equipment.sync_sdk", "equipment.query"):
                    managed = client.app.state.resources.get(res_name)
                    assert tool_resource_ids[res_name] == {id(managed)}, (res_name, tool_resource_ids[res_name])
                    assert route_resource_ids[res_name] == {id(managed)}, (res_name, route_resource_ids[res_name])
                assert dataset.ack_attempts.get("ALM-1002") == 1, dataset.ack_attempts
                print("[PASS] 6. Ordinary business routes share exact managed resource instances with Agent tools")

            # Check 8: Embedded /mcp exposure using the exact same tools, plant-scope isolation, write confirmation & receipts
            equipment_tools.resolve_gateway = original_resolve  # type: ignore[assignment]
            eq_routes.resolve_gateway = original_resolve  # type: ignore[assignment]
            asyncio.run(
                _verify_embedded_mcp_loopback(
                    build_equipment_application=build_equipment_application,
                    dataset_cls=MockEquipmentDataset,
                    create_app=create_app,
                    model_base_url=llm.base_url,
                )
            )
            print("[PASS] 8. Embedded /mcp exposure, two-user plant-scope isolation, confirmed write, replay defense & receipts verified")

    finally:
        llm.close()

    print("\nALL 8 EQUIPMENT INTEGRATION VERIFICATION CHECKS PASSED.")


if __name__ == "__main__":
    main()
