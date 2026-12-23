"""Per-attempt discovery. Lookup never mutates the grant for the current response."""
from functools import partial

from .discovery import DiscoverCapabilities, Item, MAX_CANDIDATES, SearchKnowledge, normalize, search


class Capabilities:
    def __init__(self, attempt, business):
        self.attempt = attempt
        self.business = business
        self.catalog = []
        self.candidates = []
        self.pending = {}
        self.receipts = {}
        self.last_queries = set()
        self.repeated = False
        self.missing = []
        self.sent_skills = frozenset()

    async def discover(self, args, key, state):
        mode = args.get("mode")
        resources = {"mode": mode} if mode in ("list", "find") else {}
        action = partial(self._search, resources=resources)
        return await self.attempt.internal_result("discovery", key, action, args, resources=resources)

    async def _search(self, args, key, *, resources):
        items = []
        for item in self.catalog:
            if item.kind == "tool" and item.name == SearchKnowledge.name:
                if libraries := await self.attempt.knowledge.readable():
                    items.append(Item("tool", item.name, SearchKnowledge.describe(libraries)))
            elif item.kind == "skill" or self.attempt.tools.model_available(item.name):
                items.append(item)
        # Compare the next offer with the actual page, including any scope changes.
        self.catalog = items
        result, matches = search(items, args)
        skills = [item.name for item in matches if item.kind == "skill"]
        if skills:
            resources["skill_matches"] = skills
        if result["status"] == "unavailable":
            return result
        if args["mode"] == "find":
            query = normalize(args["query"]), args.get("kind")
            if query in self.last_queries and all(item in self.candidates for item in matches):
                self.repeated = True
                return {"status": "unchanged"}
            if result["status"] == "not_found" and self.missing:
                labels = [Item("tool", label, label) for label in self.missing]
                _, related = search(labels, args)
                if related:
                    result = {"status": "unavailable", "functions": [m.name for m in related]}
            self.pending[key] = (query, matches)
        else:
            self.pending[key] = (None, [])
        return result

    def prepare(self, tools, mode, missing):
        """Recheck the previous step against middleware and live bindings before offering anything."""
        skills = self.attempt.skills
        names = {tool["function"]["name"] for tool in tools}
        catalog = []
        if mode == "auto":
            for tool in tools:
                fn = tool["function"]
                if fn["name"] in self.business:
                    target = (self.attempt.tools.model_targets.get(fn["name"])
                              if fn["name"] != SearchKnowledge.name else None)
                    purpose = target.binding.description if target else ""
                    catalog.append(Item("tool", fn["name"], fn.get("description") or "", purpose or ""))
            if skills.packages and skills.viewer.name in names:
                catalog.extend(Item("skill", name, pkg.skill.description) for name, pkg in skills.packages.items())

        self.receipts = {key: items for key, (_, items) in self.pending.items() if items}
        if catalog != self.catalog or missing != self.missing:
            self.last_queries.clear()
            # A directory page may mention a capability removed between model calls.
            self.attempt.offloader.trimmed.update(self.pending.keys() - self.receipts.keys())
        self.catalog, self.missing = catalog, missing
        queries = {query for query, _ in self.pending.values() if query}
        if queries:
            self.last_queries = queries
            found = dict.fromkeys(item for _, items in self.pending.values() for item in items)
            self.candidates = list(found)[:MAX_CANDIDATES]
        self.pending.clear()
        self.candidates = [item for item in self.candidates if item in catalog]
        self.sent_skills = frozenset()

    def receipt(self, key, block):
        """Only acknowledge matches that survived the combined limit, policy and budget."""
        if not (matches := self.receipts.get(key)):
            return block
        count = sum(item in self.candidates for item in matches)
        if count == len(matches):
            return block
        output = '{"status":"partial"}' if count else '{"status":"deferred"}'
        return block.model_copy(update={"output": output})

    def drop_optional(self):
        if len(self.candidates) <= 1:
            return False
        self.candidates.pop()
        return True

    def narrow(self, tools):
        tool_names = {item.name for item in self.candidates if item.kind == "tool"}
        skills = self.attempt.skills
        offered = [item.name for item in self.candidates if item.kind == "skill"]
        hidden = self.business - tool_names
        if not self.catalog or self.repeated:
            hidden.add(DiscoverCapabilities.name)
        self.repeated = False
        if skills.packages and not offered:
            hidden.add(skills.viewer.name)
        self.sent_skills = frozenset(offered)
        return [tool for tool in tools if tool["function"]["name"] not in hidden]
