"""Combine visible snapshots with separately committed titles and replies."""
from .content import project
from .contracts import TERMINAL


def needs_replies(run, events):
    if not run["reply_ids"] or run["status"] not in TERMINAL:
        return False
    # Unsuccessful protected attempts may have private SDK blocks written
    # after their last confirmed public event. Legacy attempts keep their rules.
    return run["status"] == "completed" or not any(
        event.event_type == "run.accepted" and event.payload.get("event_only_on_failure")
        for event in events
    )


class Sessions:
    def __init__(self, store, *, read_replies=None, title=None):
        self.store = store
        self.read_replies = read_replies
        self.title = title

    async def sessions(self):
        summaries = await self.store.sessions()
        if self.title and summaries:
            for row in summaries:
                row["title"] = (await self.title(row["session_id"])) or row["title"]
            visible = await self.store.visible_sessions()
            summaries = [row for row in summaries if row["session_id"] in visible]
        return summaries

    async def session(self, sid):
        title = None
        needs_title = self.title is not None
        finals = {}
        while True:
            view, by_run = await self.store.snapshot(sid)
            if needs_title:
                title = await self.title(sid)
                needs_title = False
                continue
            pending = [
                run
                for run in view["runs"]
                if self.read_replies
                and needs_replies(run, by_run[run["run_id"]])
                and run["run_id"] not in finals
            ]
            if not pending:
                for run in view["runs"]:
                    project(run, by_run[run["run_id"]], finals.get(run["run_id"], []))
                view["title"] = title or view["title"]
                return view
            # SDK owns a separate transaction. Re-read visibility and the cursor
            # after it returns; immutable terminal runs only need fetching once.
            for run in pending:
                finals[run["run_id"]] = await self.read_replies(sid, run["reply_ids"])

    async def run(self, rid):
        view, events = await self.store.run_snapshot(rid)
        sid = view["session_id"]
        replies = []
        if self.read_replies and needs_replies(view, events):
            replies = await self.read_replies(sid, view["reply_ids"])
            # Terminal runs are immutable. A later session revision can add other
            # runs but cannot change this projection. Deletion must still hide it.
            await self.store.revision(sid)
        project(view, events, replies)
        return view
