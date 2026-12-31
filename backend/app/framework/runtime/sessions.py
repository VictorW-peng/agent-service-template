"""Combine visible snapshots with separately committed titles and replies."""
from collections import defaultdict
from types import MappingProxyType

from .content import project
from .contracts import TERMINAL, KnowledgeSource
from .errors import Missing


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
            # The SDK reader can project titles in bulk. Standalone title callbacks
            # still receive one session id, as they do for a detail view.
            reader = getattr(self.title, "__self__", None)
            titles = getattr(reader, "titles", None)
            names = await titles([row["session_id"] for row in summaries]) if titles else None
            for row in summaries:
                sid = row["session_id"]
                name = names.get(sid) if names is not None else await self.title(sid)
                row["title"] = name or row["title"]
            visible = await self.store.visible_sessions()
            summaries = [row for row in summaries if row["session_id"] in visible]
        return summaries

    async def session(self, sid):
        title = None
        needs_title = self.title is not None
        finals = {}
        while True:
            view, by_run = await self.store.snapshot(sid)
            read_sdk = needs_title
            if needs_title:
                title = await self.title(sid)
                needs_title = False
            pending = {}
            for run in view["runs"]:
                rid = run["run_id"]
                if self.read_replies and rid not in finals and needs_replies(run, by_run[rid]):
                    pending[rid] = run["reply_ids"]
            if pending:
                reply_ids = list(dict.fromkeys(reply for ids in pending.values() for reply in ids))
                blocks = defaultdict(list)
                for block in await self.read_replies(sid, reply_ids):
                    blocks[block["reply_id"]].append(block)
                for rid, ids in pending.items():
                    finals[rid] = [block for reply in ids for block in blocks[reply]]
                read_sdk = True
            # SDK reads use separate transactions. Recheck ownership and visibility
            # after those reads, reloading the full event history only on change.
            if read_sdk and await self.store.revision(sid) != view["cursor"]:
                continue
            for run in view["runs"]:
                project(run, by_run[run["run_id"]], finals.get(run["run_id"], []))
            view["title"] = title or view["title"]
            return view

    async def original(self, rid, number):
        view, _ = await self.store.run_snapshot(rid)
        delivery = view["knowledge_delivery"]
        if delivery and (origin := delivery["origins"].get(str(number))):
            for item in delivery["citations"]:
                if item["number"] == number:
                    location = item.get("location")
                    source = KnowledgeSource(
                        item["library"], item["document_id"], item["chunk_id"], item["title"],
                        item.get("version"), MappingProxyType(location) if location else None,
                    )
                    return source, origin
        raise Missing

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
