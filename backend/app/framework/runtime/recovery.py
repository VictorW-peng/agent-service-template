import asyncio

from .errors import AdmissionUnconfirmed, DatabaseUnavailable, Missing
from .observation_log import emit


async def commit_with_retry(command, rid, *args, **kwargs):
    """Only retry commands whose original commit can be identified."""
    delay = 0.1
    while True:
        try:
            return await command(rid, *args, **kwargs)
        except DatabaseUnavailable:
            pass
        if delay == 0.1:
            emit("run.retry", level="WARNING", stage="commit", run_id=rid, reason="database_unavailable")
        await asyncio.sleep(delay)
        delay = min(delay * 2, 5)


class Recovery:
    def __init__(self, store, purge, notify):
        self.store = store
        self.purge = purge
        self.notify = notify
        self.reconciliations = set()

    async def restore(self):
        for sid in await self.store.pending_deletions():
            try:
                await self.purge(sid)
            except OSError:
                # Workspace cleanup precedes DB purge. Retry the tombstone next boot.
                emit("session.purge", level="WARNING", session_id=sid, stage="startup",
                     status="deferred", reason="workspace_cleanup_failed")
        await self.store.recover()

    async def admit(self, admission, finish):
        try:
            ids = await admission
        except AdmissionUnconfirmed as exc:
            task = asyncio.create_task(self.interrupt_unconfirmed(exc.ids, finish))
            self.reconciliations.add(task)
            task.add_done_callback(self.reconciliations.discard)
            # Bound the HTTP wait. Reconciliation continues through a database outage.
            await asyncio.wait({task}, timeout=1)
            raise
        return ids

    async def interrupt_unconfirmed(self, ids, finish):
        try:
            status = await finish(ids["run_id"], "interrupted", error_code="admission_unconfirmed",
                                  error_message="提交确认丢失，运行已中断。")
        except Missing:
            return  # The transaction rolled back.
        except Exception:
            emit("run.recovery", level="ERROR", stage="admission", status="failed", **ids)
        else:
            emit("run.recovery", stage="admission", status=status, **ids)
            self.notify(ids["session_id"])
