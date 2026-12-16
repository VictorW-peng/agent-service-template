import asyncio
import logging

from .errors import AdmissionUnconfirmed, DatabaseUnavailable, Missing

logger = logging.getLogger(__name__)


async def commit_with_retry(command, rid, *args, **kwargs):
    """Only retry commands whose original commit can be identified."""
    delay = 0.1
    while True:
        try:
            return await command(rid, *args, **kwargs)
        except DatabaseUnavailable:
            pass
        if delay == 0.1:
            logger.warning("Connection unavailable while saving run %s, retrying", rid)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 5)


class Recovery:
    def __init__(self, store, purge, finish, notify):
        self.store = store
        self.purge = purge
        self.finish = finish
        self.notify = notify
        self.reconciliations = set()

    async def restore(self):
        for sid in await self.store.pending_deletions():
            await self.purge(sid)
        await self.store.recover()

    async def admit(self, admission):
        try:
            ids = await admission
        except AdmissionUnconfirmed as exc:
            task = asyncio.create_task(self.interrupt_unconfirmed(exc.ids))
            self.reconciliations.add(task)
            task.add_done_callback(self.reconciliations.discard)
            # Bound the HTTP wait. Reconciliation continues through a database outage.
            await asyncio.wait({task}, timeout=1)
            raise
        return ids

    async def interrupt_unconfirmed(self, ids):
        try:
            await self.finish(ids["run_id"], "interrupted", error_code="admission_unconfirmed",
                              error_message="提交确认丢失，运行已中断。")
        except Missing:
            return  # The transaction rolled back.
        except Exception as error:
            logger.error("Could not reconcile run %s (%s)", ids["run_id"], type(error).__name__)
        else:
            self.notify(ids["session_id"])
