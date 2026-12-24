"""Drive the real Agent run API and match restricted evidence across the two processes."""

import asyncio
from collections import Counter
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import replace
import json
import re
import runpy
import secrets
from unittest.mock import patch

from app.bootstrap import application
from app.extensions import AccessPolicy, Login, Permit, Principal, ReadOnly, RunHooks, ToolAdapterSet
from app.framework.tools.catalog import open_catalog
from app.framework.tools.mcp_transport import MCPTransport
from app.framework.tools.static_mcp import load_static
from support.runs import model_stream, replay, wait_run, with_model
from support.tool_audit import audit_rows

USER_INPUT = "Check equipment"
SCENARIOS = (
    # Mode, user, expected run status, audit rows.
    ("normal", "u1", "completed", 4),
    ("reverse", "u1", "completed", 2),
    ("limited", "u2", "completed", 1),
    ("local-denial", "u1", "failed", 1),
    ("remote-denial", "u2", "failed", 1),
    ("timeout", "u1", "failed", 1),
    ("client", "u1", "failed", 1),
)


class Probe(MCPTransport):
    """Observe outgoing JSON-RPC messages after the real client serializes them."""

    def __init__(self, credentials, signer):
        super().__init__()
        self.credentials = credentials
        self.signer = signer
        self.users = {uid: secrets.token_urlsafe(24) for uid in ("u1", "u2")}
        self.tokens = set()
        self.grants = ContextVar("grants", default=None)
        self.expected = {}
        self.receipts = {}
        self.sent = {}
        self.rows = {}
        self.scenarios = {}
        self.visible = []
        self.violations = []

    async def resolve(self, request):
        for uid, token in self.users.items():
            if request.headers.get("Authorization") == "Bearer " + token:
                return Login(principal=Principal(user_id=uid))
        return None

    async def decide(self, login, target):
        if target.kind != "tool":
            return Permit()
        if self.mode == "local-denial":
            return None
        name = target.source[-1]
        if name == "public_info":
            return Permit(public=True)
        if name not in ("alarms", "status"):
            return None
        token = self.signer(
            self.credentials["MCP_DELEGATION_SECRET"], "equipment",
            subject=login.principal.user_id, scopes=["equipment." + name],
            delegation={"jti": secrets.token_hex(16)},
        )["app/delegation"]
        self.tokens.add(token)
        if (grants := self.grants.get()) is not None:
            grants.append(token)
        return Permit(scope_ref="equipment-read", delegation=token)

    async def call(self, endpoint, name, arguments, *, before_send, received):
        # Each authorization check rotates the test grant. Follow just this task, even in gather().
        grants = []
        context = self.grants.set(grants)
        inv = None

        async def dispatch():
            nonlocal inv
            meta = await before_send()
            inv = meta["app/invocation_id"]
            if name != "public_info":
                self.expected[inv] = grants[-1]
            return meta

        def receipt(result):
            if result.is_error:
                error = result.meta["app/tool_error"]
                fields = (error["request_id"], error["code"], error["execution_state"])
            else:
                fields = (result.structured_content["result_meta"]["request_id"], None, None)
            self.receipts[inv] = fields
            received(result)

        try:
            return await super().call(endpoint, name, arguments, before_send=dispatch, received=receipt)
        finally:
            self.grants.reset(context)

    @asynccontextmanager
    async def http_client(self, endpoint, **kwargs):
        async with super().http_client(endpoint, **kwargs) as http:
            async def observe(request):
                headers = str(dict(request.headers))
                if any(token in headers for token in self.tokens):
                    self.violations.append("grant in shared headers")
                if request.method != "POST":
                    return
                frame = json.loads(await request.aread())
                params = frame.get("params", {})
                meta = {k: v for k, v in params.get("_meta", {}).items() if k.startswith("app/")}
                if "agent-service/delegation" in params.get("_meta", {}):
                    self.violations.append("legacy delegation")
                if frame.get("method") != "tools/call":
                    if meta:
                        self.violations.append("tracking outside call")
                    return
                name = params["name"]
                grant = meta.pop("app/delegation", None) if name != "public_info" else None
                if set(meta) != {"app/run_id", "app/invocation_id"}:
                    self.violations.append("unexpected metadata")
                    return
                inv = meta["app/invocation_id"]
                if name != "public_info" and (not grant or grant != self.expected.get(inv)):
                    self.violations.append("missing final grant")
                if inv in headers or meta["app/run_id"] in headers:
                    self.violations.append("tracking in shared headers")
                if inv in self.sent:
                    self.violations.append("replayed invocation")
                self.sent[inv] = (meta["app/run_id"], name, http)

            hooks = http.event_hooks["request"]
            hooks.append(observe)
            try:
                yield http
            finally:
                hooks.remove(observe)

    def bind(self, run):
        async def after_result(result):
            async def query(name="alarms", device="A08"):
                return await run.call_mcp("equipment", name, {"workshop_id": "W01", "device_id": device})

            if self.mode == "normal":
                await run.call_mcp("equipment", "public_info", {})
                await query("status")
                await query()
                await run.call_mcp("equipment", "public_info", {})
            elif self.mode == "reverse":
                await asyncio.gather(query(), query())
            elif self.mode == "limited":
                await query(device="B09")
            else:
                await query()

        return RunHooks(after_result=after_result)

    def submit(self, client, app, mode, uid, expected, row_count):
        self.mode = mode
        (app / "mode").write_text(mode, encoding="ascii")
        headers = {"Authorization": "Bearer " + self.users[uid]}
        client.headers.update(headers)
        accepted = client.post("/api/runs", json={"input": USER_INPUT})
        assert accepted.status_code == 202
        rid, sid = accepted.json()["run_id"], accepted.json()["session_id"]
        run = wait_run(client, rid, timeout=30)
        self.scenarios[rid] = mode
        assert run["status"] == expected, (mode, run["status"], "unexpected run status")
        assert run["tools"] == []
        self.visible.append(run)
        history = client.get("/api/sessions/" + sid).json()
        assert history["runs"] == [run]
        self.visible.append(history)
        for _ in range(2):
            events = replay(client, sid, headers=headers)
            assert [e["status"] for e in events if e["type"] == "run.ended"] == [expected]
            self.visible.append(events)
        rows = [row for row in audit_rows(client) if row["run_no"] == rid]
        assert len(rows) == row_count, mode
        for row in rows:
            assert row["owner_id"] == uid and row["owner_kind"] == "user"
            assert (row["source"], row["service_name"], row["initiator"]) == ("static", "equipment", "business")
            assert row["service_version"] is None
            assert row["invocation_id"] not in self.rows
            self.rows[row["invocation_id"]] = row

    def match_requests(self, finished, started, source):
        assert not self.violations, self.violations
        assert len(self.rows) == 11
        assert len(self.sent) == len(finished) == len(started) == 10
        assert len({event["request_id"] for event in finished}) == len(finished)
        for evidence in (started, finished):
            assert Counter(event["invocation_id"] for event in evidence) == Counter(self.sent.keys())
        server = {event["invocation_id"]: event for event in finished}
        assert all(server[e["invocation_id"]]["request_id"] == e["request_id"] for e in started)
        calls = Counter(item["invocation_id"] for item in source)
        for item in source:
            event = server[item["invocation_id"]]
            assert all(item[key] == event[key] for key in ("request_id", "run_id"))
        arrival = [e["invocation_id"] for e in source if self.scenarios[e["run_id"]] == "reverse"]
        completion = [e["invocation_id"] for e in finished if self.scenarios[e["run_id"]] == "reverse"]
        assert len(arrival) == 2 and completion == arrival[::-1]
        assert self.sent[arrival[0]][2] is not self.sent[arrival[1]][2]
        regular = [http for rid, _, http in self.sent.values() if self.scenarios[rid] == "normal"]
        assert len(regular) == 4 and all(http is regular[0] for http in regular)
        assert [name for rid, name, _ in self.sent.values() if self.scenarios[rid] == "normal"] == [
            "public_info", "status", "alarms", "public_info"]
        print("Concurrent arrival", *(inv[:8] for inv in arrival), "completion", *(inv[:8] for inv in completion))
        return server, calls

    def check_disclosure(self, logs, server):
        visible = json.dumps(self.visible, ensure_ascii=False)
        assert not re.search(r"\b(?:u1|u2)\b", logs), "user ID in ordinary logs"
        internal = logs + "\n" + str(self.rows)
        assert USER_INPUT not in internal, "user input in logs or audit"
        evidence = internal + visible
        for marker in (*self.credentials.values(), *self.tokens, *self.users.values(),
                       "TEMP_001", "主轴温度异常", "J08_PUBLIC_PROBE", "device_id", "workshop_id"):
            assert marker not in evidence, "restricted test marker found"
        assert not re.search(r"\b(?:W01|A08|B09)\b", evidence)
        for key in ("authorization", "upstream_state", "request_id", "app/delegation", "owner_id"):
            assert key not in visible
        assert all(inv not in visible for inv in self.rows)
        assert all(event["request_id"] not in visible for event in server.values())

    def check_receipt(self, mode, row, event):
        inv = row["invocation_id"]
        if mode == "client":
            assert inv not in self.receipts
            assert (row["outcome"], row["reason"], row["request_id"], row["upstream_state"]) == (
                "unknown", "timeout", None, None)
            assert (event["status"], event["execution_state"]) == ("success", "completed")
            return
        assert row["request_id"] == event["request_id"]
        if mode in ("remote-denial", "timeout"):
            code, state, status = (
                ("ACCESS_DENIED", "not_sent", "rejected") if mode == "remote-denial"
                else ("DEPENDENCY_TIMEOUT", "unknown", "timeout")
            )
            assert (event["error_code"], event["execution_state"], event["status"]) == (code, state, status)
            assert self.receipts[inv] == (event["request_id"], code, state)
            assert (row["outcome"], row["reason"], row["upstream_state"]) == ("failed", "mcp_" + code.lower(), state)
        else:
            assert self.receipts[inv] == (event["request_id"], None, None)
            assert row["outcome"] == event["status"] == "success"
            assert event["execution_state"] == "completed" and row["upstream_state"] is None

    def verify(self, agent_log, service_log, finished, started, source):
        server, calls = self.match_requests(finished, started, source)
        self.check_disclosure(agent_log + "\n" + service_log, server)
        print("case tool run invocation MCP_request Agent_outcome MCP_status execution source_count")
        for inv, row in self.rows.items():
            rid, name = row["run_no"], row["tool_name"]
            mode = self.scenarios[rid]
            assert inv in agent_log
            if mode != "normal":
                assert name == "alarms"
            if mode == "local-denial":
                assert inv not in self.sent and inv not in server and calls[inv] == 0
                assert (row["authorization"], row["dispatch"], row["outcome"]) == ("denied", "not_sent", "not_executed")
                assert row["request_id"] is None
                print(mode, name, rid[:8], inv[:8], "-", row["outcome"], "-", "-", 0)
                continue
            assert self.sent[inv][:2] == (rid, name)
            event = server[inv]
            assert (event["service_name"], event["service_version"]) == ("equipment", "1.4")
            assert (event["run_id"], event["tool_name"], event["read_only"]) == (rid, name, True)
            assert event["request_id"] != event["http_request_id"]
            assert row["authorization"] == "allowed" and row["dispatch"] == "dispatched"
            public = name == "public_info"
            assert row["basis"] == ("public" if public else "restricted")
            assert event["authentication_status"] == ("not_required" if public else "passed")
            assert event["authorization_status"] == (
                "not_required" if public else "denied" if mode == "remote-denial" else "passed")
            assert calls[inv] == int(not public and mode != "remote-denial")
            self.check_receipt(mode, row, event)
            print(mode, name, rid[:8], inv[:8], event["request_id"][:8], row["outcome"], event["status"],
                  event["execution_state"], calls[inv])


def exercise(url, app, credentials):
    probe = Probe(credentials, runpy.run_path(str(app / "backend/tests/support/signing.py"))["signed_meta"])
    business = replace(
        application, access=AccessPolicy(resolve=probe.resolve, decide=probe.decide), bind=probe.bind,
        tool_adapters=(ToolAdapterSet(operations={"query": ReadOnly()}),),
    )
    names = ["public_info", "status", "alarms"]
    binding = app.parent / "static.json"
    binding.write_text(json.dumps({"equipment": dict(
        url=url + "/mcp", transport="streamable_http", tools=names,
        policies={name: {"operation": "query"} for name in names},
        headersFromEnv={"Authorization": "MCP_SERVICE_AUTH_VALUE"}, credentialOrigin=url,
    )}), encoding="utf-8")

    def respond(request):
        probe.visible.append(json.loads(request.content))
        return model_stream({"content": "done"}, "stop")

    @asynccontextmanager
    async def catalog():
        async with open_catalog(transport=probe, static_bindings=load_static(binding)) as registry:
            try:
                yield registry
            finally:
                await probe.aclose()

    with with_model(respond, business=business, catalog_factory=catalog, AGENT_AUTH_MODE="required",
                    MCP_SERVICE_AUTH_VALUE="Bearer " + credentials["SECURITY_BEARER_TOKEN"]) as client:
        for mode, uid, expected, row_count in SCENARIOS:
            timeout = patch.object(client.app.state.catalog, "call_timeout", 0.6) if mode == "client" else nullcontext()
            with timeout:
                probe.submit(client, app, mode, uid, expected, row_count)
    return probe
