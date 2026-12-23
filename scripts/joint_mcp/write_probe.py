"""Exercise MCP-05 with real signed requests and the example's in-memory device."""
from collections import Counter
from dataclasses import replace
import json
import re
import runpy
import secrets
import time

from app.bootstrap import application
from app.extensions import (
    AccessPolicy, Login, OperationKey, OperationNotExecuted, Permit, Preview, Principal, ReadOnly,
    RunHooks, ToolAdapterSet, WriteOperation,
)
from app.framework.config.settings import service_identity
from support.runs import model_stream, replay, wait_confirmation, wait_run, with_model
from support.tool_audit import audit_rows

WRITE = "acknowledge_alarm"
RECEIPT = "get_operation_receipt"
SERVICE = "equipment"
# Each positive case has its own real example alarm. Cases stopped before dispatch reuse one reference.
CASES = {
    "reject": "eX7", "expire": "eX7", "revoke": "eX7", "stop_before": "eX7",
    "remote_denial": "eX7", "approve": "eX7", "lost": "tV6", "stop_after": "fM8", "unverified": "kQ3",
}


class WriteProbe:
    def __init__(self, app, credentials):
        self.app = app
        self.credentials = credentials
        self.sign = runpy.run_path(str(app / "backend/tests/support/signing.py"))["signed_meta"]
        self.login = secrets.token_urlsafe(24)
        self.rows = {}
        self.visible = []
        self.tokens = set()
        self.grants = Counter()
        self.cases = {}
        self.revoked = False
        self.sent = set()
        self.issues = {}

    async def resolve(self, request):
        if request.headers.get("Authorization") == "Bearer " + self.login:
            return Login(principal=Principal(user_id="u2" if self.mode == "remote_denial" else "u1"))

    async def decide(self, login, target):
        if target.kind != "tool":
            return Permit()
        name = target.source[-1]
        if self.revoked or (self.mode == "unverified" and name == RECEIPT):
            return None
        assert name in (WRITE, RECEIPT)
        self.grants[self.mode, name] += 1
        token = self.sign(
            self.credentials["MCP_DELEGATION_SECRET"], SERVICE, app=service_identity()[1],
            subject=login.principal.user_id, scopes=["equipment." + name],
            delegation={"jti": secrets.token_hex(16)},
        )["app/delegation"]
        self.tokens.add(token)
        return Permit(scope_ref="device-" + name, delegation=token)

    def bind(self, run):
        async def invoke(ref):
            return await run.call_mcp(SERVICE, WRITE, dict(workshop_id="W01", device_id="A08", alarm_ref=ref))

        async def after_result(result):
            try:
                await invoke(CASES.get(self.mode, "tV6"))
            except OperationNotExecuted as exc:
                self.issues[self.mode] = exc.kind
                if self.mode == "unverified":
                    try:
                        await invoke("eX7")
                    except OperationNotExecuted as blocked:
                        self.issues["following"] = blocked.kind
                    else:
                        raise AssertionError("unverified write did not block the next operation")
        return RunHooks(after_result=after_result)

    def run(self, client, mode, retry=None):
        self.mode, self.revoked = mode, False
        (self.app / "mode").write_text(mode, encoding="utf-8")
        ids = (client.post(f"/api/runs/{retry}/retry") if retry else
               client.post("/api/runs", json={"input": "Check alarm"})).json()
        rid, sid = ids["run_id"], ids["session_id"]
        cid = None
        if not retry:
            pending = wait_confirmation(client, rid)
            cid = pending["confirmation_id"]
            path = f"/api/runs/{rid}/confirmations/{cid}"
            approval = {"decision": "approve"}
            if mode == "stop_before":
                client.post(f"/api/runs/{rid}/stop").raise_for_status()
            elif mode == "revoke":
                self.revoked = True
            elif mode == "reject":
                client.post(path, json={"decision": "reject"}).raise_for_status()
            elif mode != "expire":
                if mode == "approve":
                    assert client.post(path, json=dict(approval, alarm_ref="fM8")).status_code == 422
                    assert wait_confirmation(client, rid)["confirmation_id"] == cid
                client.post(path, json=approval).raise_for_status()
                if mode == "approve":
                    assert client.post(path, json=approval).status_code == 200
                if mode == "stop_after":
                    end = time.monotonic() + 5
                    while rid not in (self.app / "source.jsonl").read_text("utf-8"):
                        if time.monotonic() >= end:
                            raise TimeoutError("no device handoff")
                        time.sleep(0.01)
                    client.post(f"/api/runs/{rid}/stop").raise_for_status()
        view = wait_run(client, rid)
        if mode == "expire":
            assert client.post(path, json=approval).status_code == 409
        if mode == "revoke":
            assert view["error_code"] == "access_revoked"
        if mode.startswith("stop_"):
            assert view["status"] == "stopped"
        if retry:
            assert view["original_run_id"] == retry and not view["confirmations"]
        else:
            item, = view["confirmations"]
            expected = {"reject": "rejected", "expire": "expired", "revoke": "invalidated",
                        "stop_before": "invalidated"}.get(mode, "approved")
            assert item["resolution"] == expected, (mode, item["resolution"])
            if mode in ("approve", "lost"):
                assert item["execution"] == "completed", (mode, item["execution"])
        self.visible.extend([view, client.get("/api/sessions/" + sid).json(),
                             replay(client, sid, headers={"authorization": "Bearer " + self.login})])
        self.cases[rid] = mode, cid
        for row in audit_rows(client):
            if row["run_no"] == rid:
                inv = row["invocation_id"]
                self.rows[inv] = row
                if row["dispatch"] == "dispatched":
                    self.sent.add(inv)
        return rid

    def verify(self, agent_log, server_log, finished, started, source):
        assert self.sent == {row["invocation_id"] for row in started}
        assert Counter(self.sent) == Counter(row["invocation_id"] for row in finished)
        server = {row["invocation_id"]: row for row in finished}
        effects = Counter()
        counts = {row["invocation_id"]: row["count"] for row in source}
        for event in source:
            inv = event["invocation_id"]
            row = self.rows[inv]
            assert row["operation_id"] == event["operation_id"] and row["run_no"] == event["run_id"]
            assert event["request_id"] == server[inv]["request_id"]
            effects[self.cases[row["run_no"]][0]] += event["count"]
        assert effects == Counter(approve=1, lost=1, stop_after=1, unverified=1)
        assert len(source) == 4 and source[-1]["total"] == 4
        assert self.issues.get("following") == "write_blocked"
        original = next(row for row in self.rows.values() if self.cases[row["run_no"]][0] == "lost"
                        and row["tool_name"] == WRITE)
        print("mode tool run confirmation invocation operation MCP_request dispatch source_state effects")
        for inv, row in self.rows.items():
            mode, cid = self.cases[row["run_no"]]
            event = server.get(inv, {})
            if event:
                assert event["run_id"] == row["run_no"]
                if row["request_id"]:
                    assert row["request_id"] == event["request_id"]
            if mode == "retry" or row["tool_name"] == RECEIPT:
                assert row["operation_id"] == original["operation_id"] or mode == "unverified"
            if mode == "remote_denial":
                assert event["status"] == "rejected" and row["upstream_state"] == "not_sent"
            if mode in ("reject", "expire", "revoke", "stop_before", "retry") and row["tool_name"] == WRITE:
                assert row["dispatch"] == "not_sent"
            if row["tool_name"] == RECEIPT:
                assert row["related_invocation_id"]
                if mode == "unverified":
                    assert row["authorization"] == "denied" and row["dispatch"] == "not_sent"
                else:
                    assert self.grants[mode, RECEIPT] and row["related_invocation_id"] == original["invocation_id"]
            if row["tool_name"] == WRITE and mode in ("approve", "lost", "unverified", "stop_after"):
                assert self.grants[mode, WRITE] >= 2
            print(mode, row["tool_name"], row["run_no"][:8], (cid or "-")[:8], inv[:8],
                  (row["operation_id"] or "-")[:8], event.get("request_id", "-")[:8], row["dispatch"],
                  row["upstream_state"] or "-", counts.get(inv, 0) if row["tool_name"] == WRITE else "-")
        for mode in ("lost", "retry"):
            assert any(self.cases[row["run_no"]][0] == mode and row["tool_name"] == RECEIPT
                       and row["upstream_state"] == "completed" for row in self.rows.values())
        visible = json.dumps(self.visible)
        material = visible + str(self.rows) + agent_log + server_log
        assert not re.search(r"eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+", material), "signed token disclosed"
        for value in [*self.tokens, *self.credentials.values(), self.login, "workshop_id", "device_id"]:
            assert value not in material, "sensitive field disclosed"
        assert original["operation_id"] not in visible


def exercise(url, app, credentials):
    probe = WriteProbe(app, credentials)
    policy = WriteOperation(
        identify=lambda ctx: OperationKey("alarm.ack", ctx.arguments["alarm_ref"]),
        describe=lambda ctx: Preview("确认报警", ctx.arguments["alarm_ref"], {"状态": "已确认"}, "更新模拟设备"),
    )
    business = replace(application, access=AccessPolicy(resolve=probe.resolve, decide=probe.decide),
                       tool_adapters=(ToolAdapterSet(operations={"ack": policy, "query": ReadOnly()}),),
                       bind=probe.bind)
    binding = app.parent / "write.json"
    binding.write_text(json.dumps({SERVICE: dict(
        url=url + "/mcp", transport="streamable_http", tools=[WRITE, RECEIPT], modelTools=[],
        policies={WRITE: dict(operation="ack", writeContract="mcp-05", audience=SERVICE, receiptTool=RECEIPT),
                  RECEIPT: dict(operation="query")},
        headersFromEnv={"Authorization": "MCP_SERVICE_AUTH_VALUE"}, credentialOrigin=url,
    )}), encoding="utf-8")
    with with_model(lambda request: model_stream({"content": "done"}, "stop"), business=business,
                    AGENT_STATIC_MCP_FILE=str(binding), AGENT_AUTH_MODE="required",
                    MCP_DELEGATION_SECRET=credentials["MCP_DELEGATION_SECRET"],
                    MCP_SERVICE_AUTH_VALUE="Bearer " + credentials["SECURITY_BEARER_TOKEN"],
                    AGENT_CONFIRMATION_TIMEOUT_SECONDS="2", AGENT_ACCESS_RECHECK_SECONDS="0.25") as client:
        client.headers.update({"Authorization": "Bearer " + probe.login})
        for mode in CASES:
            rid = probe.run(client, mode)
            if mode == "lost":
                probe.run(client, "retry", retry=rid)
    return probe
