"""Compare the business handoff, independent logs and user-facing snapshots."""
from dataclasses import replace

import pytest

from app.bootstrap import application
from app.extensions import (
    OperationKey, Preview, RunHooks, WriteEvidence, WriteOperation, current_tool_call, tool_policy,
)
from app.framework.db.schema import confirmation_audits
from support.access import TestAccess
from support.runs import model_stream, wait_confirmation, wait_run, with_model
from support.tool_audit import audit_rows


def decisions(client):
    async def read():
        async with client.app.state.business_transaction() as conn:
            rows = await conn.execute(confirmation_audits.select())
            return [dict(row) for row in rows.mappings()]
    return client.portal.call(read)


def test_same_subject_can_recover_an_owned_receipt_without_reusing_approval():
    access, effects, queries, results = TestAccess(), [], [], []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("completed", "service")

        async def lookup(self, subject, operation_id):
            queries.append((subject.user_id, current_tool_call(), operation_id))
            return WriteEvidence("completed", "lookup", value="private-receipt")

        def restore(self, ctx, evidence):
            return evidence.value

    @tool_policy(WriteOperation(
        identify=lambda ctx: OperationKey("alarm", ctx.arguments["alarm"]),
        describe=lambda ctx: Preview("ack", "A08", {}, "change state"),
        receipt=Receipt(),
    ))
    async def ack(alarm: str):
        effects.append(current_tool_call())
        return "private-initial"

    def bind(run):
        async def after_result(result):
            results.append(await run.call_local(ack, alarm="private-object"))
        return RunHooks(after_result=after_result)

    business = replace(application, access=access.policy, local_tools=(ack,), bind=bind)
    with with_model(lambda req: model_stream({"content": "ok"}, "stop"), business=business,
                    AGENT_AUTH_MODE="required") as client:
        client.headers.update(access.headers("alice"))
        ids = client.post("/api/runs", json={"input": "acknowledge"}).json()
        rid = ids["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        assert wait_run(client, rid)["status"] == "completed"
        retry = client.post(f"/api/runs/{rid}/retry").json()["run_id"]
        second = wait_run(client, retry)
        assert second["status"] == "completed" and not second["confirmations"]
        assert results == ["private-initial", "private-receipt"]
        effect, = effects
        (uid, lookup, operation_id), = queries
        assert uid == "alice" and operation_id == effect.operation_id == lookup.operation_id
        assert lookup.invocation_id != effect.invocation_id
        assert any(target.kind == "data" and target.arguments == {"operation_id": operation_id}
                   for _, target in access.calls)
        sid = ids["session_id"]
        client.delete(f"/api/sessions/{sid}").raise_for_status()
        assert client.get(f"/api/runs/{rid}").status_code == 404
        logs = {row["invocation_id"]: row for row in audit_rows(client)}
        decision, = decisions(client)
        assert decision["decider_id"] == decision["owner_id"] == "alice"
        assert decision["consumed_at"] >= decision["resolved_at"] >= decision["requested_at"]
        assert decision["operation_id"] == operation_id and decision["confirmation_id"] == cid
        assert decision["invocation_id"] == effect.invocation_id
        assert len(logs) == 3
        assert logs[lookup.invocation_id]["related_invocation_id"] == effect.invocation_id
        assert logs[lookup.invocation_id]["evidence_source"] == "receipt"
        assert logs[effect.invocation_id]["dispatch_reserved_at"] and logs[effect.invocation_id]["effect"] == "write"
        assert all(row["original_run_no"] == rid and row["operation_id"] == operation_id for row in logs.values())
        assert "private-" not in str((logs, decision, second))


def test_failed_dispatch_reservation_rolls_back_consumption_and_blocks_execution():
    from sqlalchemy import event
    from app.framework.runtime.errors import StorageError

    calls = []

    @tool_policy(WriteOperation(
        identify=lambda ctx: OperationKey("ack", "A"),
        describe=lambda ctx: Preview("ack", "A", {}, "write"),
    ))
    async def ack():
        calls.append("write")

    def bind(run):
        async def after_result(result):
            await run.call_local(ack)
        return RunHooks(after_result=after_result)

    business = replace(application, local_tools=(ack,), bind=bind)
    with with_model(lambda req: model_stream({"content": "ok"}, "stop"), business=business) as client:
        rid = client.post("/api/runs", json={"input": "ack"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        engine = client.app.state.runs.store.engine.sync_engine
        failures = []

        def fail_arm(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("UPDATE") and "dispatch_reserved_at=" in statement:
                failures.append("arm")
                raise StorageError()

        event.listen(engine, "before_cursor_execute", fail_arm)
        try:
            client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
            run = wait_run(client, rid)
        finally:
            event.remove(engine, "before_cursor_execute", fail_arm)
        assert not calls and failures == ["arm"]
        assert run["status"] == "failed" and run["confirmations"][0]["execution"] == "not_sent"
        decision, = decisions(client)
        assert decision["resolution"] == "approved" and decision["consumed_at"] is None
        audit, = audit_rows(client)
        assert audit["dispatch_reserved_at"] is None and audit["dispatch"] == "not_sent"


@pytest.mark.parametrize("confirm", [False, True])
def test_uncommitted_settlement_never_allows_a_second_write(confirm):
    from sqlalchemy import event
    from app.framework.runtime.errors import StorageError

    effects, failures = [], []

    @tool_policy(WriteOperation(identify=lambda ctx: OperationKey("ack", "A"), low_risk=True,
                                confirmation="confirm" if confirm else "direct",
                                describe=lambda ctx: Preview("ack", "A", {}, "change state")))
    async def ack():
        effects.append(current_tool_call().operation_id)
        return "done"

    def bind(run):
        async def after_result(result):
            await run.call_local(ack)
        return RunHooks(after_result=after_result)

    business = replace(application, local_tools=(ack,), bind=bind)
    with with_model(lambda req: model_stream({"content": "ok"}, "stop"), business=business) as client:
        engine = client.app.state.runs.store.engine.sync_engine

        def fail_settlement(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("UPDATE") and "t_write_operation" in statement and "evidence_at=" in statement:
                failures.append("settle")
                raise StorageError()

        event.listen(engine, "before_cursor_execute", fail_settlement)
        try:
            rid = client.post("/api/runs", json={"input": "ack"}).json()["run_id"]
            if confirm:
                cid = wait_confirmation(client, rid)["confirmation_id"]
                client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
            run = wait_run(client, rid)
            if confirm:
                item, = run["confirmations"]
                assert (item["resolution"], item["execution"]) == ("approved", "unknown")
        finally:
            event.remove(engine, "before_cursor_execute", fail_settlement)
        assert len(effects) == 1 and failures == ["settle"]
        first, = audit_rows(client)
        assert first["dispatch_reserved_at"] and first["operation_id"] == effects[0]
        assert first["outcome"] == "pending" and first["dispatch"] == "uncertain"
        retry = client.post(f"/api/runs/{rid}/retry").json()["run_id"]
        assert wait_run(client, retry)["status"] == "failed"
        assert len(effects) == 1 and len(decisions(client)) == int(confirm)
