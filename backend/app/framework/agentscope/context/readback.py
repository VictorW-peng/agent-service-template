"""Private, branch-local recall of complete model-visible observations."""
import json
from uuid import uuid4

from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase

from ...extensions import tokens
from ...runtime.contracts import Fragment, canonical_json
from ..discovery import DiscoverCapabilities, SearchKnowledge
from ..results import budget_for
from ...prompts.sections import follow_up_prefix
from .history import largest
from .retention import whole_sources

SEGMENT = 4096
UNAVAILABLE = {"status": "unavailable"}
OVERSIZED = {"status": "item_too_large"}


def knowledge_turn_tools(blocks):
    """Keep tool pairs, without model arguments that may quote temporary passages."""
    return [block.model_copy(update={"input": "{}"}) if block.type == "tool_call" else block
            for block in blocks if block.type in ("tool_call", "tool_result")]


class ReadContext(ToolBase):
    name = "read_context"
    description = "按引用取回历史记录或文本。start 从 0 开始，count 最多 50 条或 16384 字符。"
    is_read_only = True
    is_concurrency_safe = True
    input_schema = {
        "type": "object", "additionalProperties": False, "required": ["ref", "start", "count"],
        "properties": {"ref": {"type": "string"}, "start": {"type": "integer"}, "count": {"type": "integer"}},
    }

    async def check_permissions(self, tool_input, context):
        return PermissionDecision(PermissionBehavior.ALLOW, "Private context lookup")


def split_value(value, each):
    """Separate the selected array from its parent without duplicating siblings on reads."""
    if isinstance(value, str):
        yield "", "char", value
    elif isinstance(value, list):
        yield "", "row", value
    else:
        fields = [key for key, child in value.items() if isinstance(child, list)]
        if each is None and len(fields) == 1:
            key = fields[0]
            path = "/" + key.replace("~", "~0").replace("/", "~1")
            yield path, "row", value.pop(key)
        elif each:
            *parent, key = tokens(each)
            node = value
            for step in parent:
                node = node[int(step)] if isinstance(node, list) else node[step]
            rows = node.pop(int(key) if isinstance(node, list) else key)
            yield each, "row", rows
        if value or (not each and not fields):
            yield "", "row", [value]


def segment(ref, unit, data):
    if unit == "char":
        for i in range(0, len(data), SEGMENT):
            text = data[i:i + SEGMENT]
            yield Fragment(ref, i // SEGMENT, i, len(text), "text", text)
    elif not data:
        yield Fragment(ref, 0, 0, 0, "json", "[]")
    else:
        for i, row in enumerate(data):
            yield Fragment(ref, i, i, 1, "json", canonical_json(row))


def decode(parts, entry, start, end, first, last):
    text = entry["unit"] == "char"
    if len(parts) != last - first + 1:
        raise ValueError
    values = []
    for i, part in enumerate(parts, first):
        offset = i * SEGMENT if text else i
        length = min(SEGMENT if text else 1, entry["total"] - offset)
        if (part.ref != entry["ref"] or part.part_no != i or part.start_at != offset
                or part.length != length or part.kind != ("text" if text else "json")):
            raise ValueError
        if text:
            if len(part.payload) != length:
                raise ValueError
            values.append(part.payload)
        elif length:
            value = json.loads(part.payload)
            canonical_json(value)
            values.append(value)
        elif part.payload != "[]":
            raise ValueError
    if text:
        begin = start % SEGMENT
        return "".join(values)[begin:begin + end - start]
    return values


def prefix(page, n):
    result = dict(page, data=page["data"][:n], returned=n, partial=n < page["total"] or page["partial"])
    if "next" in page:
        result["next"] = page["start"] + n
    return result


async def fit(page, fits):
    if await fits(page):
        return page
    count = await largest(page["returned"], lambda n: fits(prefix(page, n)))
    return prefix(page, count) if count else OVERSIZED


def read_sources(origin, ref, start=None, count=None):
    source = dict(origin, ref=ref, start=start, count=count)
    source.pop("sources", None)
    if source["scope"] == "session" and source.get("read_context") is not None:
        yield dict(source, scope="object", object_key=source["read_context"])
    yield from whole_sources(source)


class RunOffloader:
    def __init__(self, attempt, accepted, protected):
        self.attempt = attempt
        self.retention = attempt.retention
        self.accepted = accepted
        self.enabled = (accepted.can_read is not None and accepted.read_fragments is not None
                        and (not protected or accepted.recheck is not None))
        self.backend = None
        self.pending = {}
        self.offloaded = {}
        self.hidden_refs = set()
        self.offloaded_text = {}
        self.pages = {}
        self.readbacks = {}
        self.sent = {}
        self.trimmed = set()

    @property
    def fragments(self):
        return tuple(part for group in self.pending.values() for part in group)

    async def offload_data_block(self, block):
        return await self.backend.offload_data_block(block)

    def add(self, origin, value, *, truncated=False):
        refs = []
        for path, unit, data in split_value(value, origin.get("each")):
            ref = uuid4().hex
            self.pending[ref] = tuple(segment(ref, unit, data))
            self.retention.refs.append(dict(ref=ref, owner_run_id=self.attempt.run_id, origin=origin,
                                            unit=unit, total=len(data), path=path, truncated=truncated))
            refs.append(ref)
        return refs

    async def offload_context(self, session_id, msgs):
        if session_id != self.attempt.run.session_id:
            raise ValueError("Unexpected session")
        refs = []
        for msg in msgs:
            for block in msg.content:
                if block.type == "text" and block.text:
                    refs.extend(self.add_history_block(msg, block))
                elif block.type == "tool_result":
                    ref = await self.offload_tool_result(session_id, block, reply=msg.id)
                    if ref:
                        refs.append(ref)
        return ",".join(refs)

    async def offload_tool_result(self, session_id, tool_result, *, reply=None):
        if session_id != self.attempt.run.session_id:
            raise ValueError("Unexpected session")
        key = reply, tool_result.id
        if key in self.offloaded or tool_result.state != "success":
            return ""
        record = self.retention.history.get(reply, {})
        origins = [*record.get("observations", ()), *self.retention.calls.values()]
        origin = next((o for o in origins if (o["reply"], o["call"]) == key), None)
        if not origin or not origin.get("readable"):
            return ""
        text = tool_result.output
        if not isinstance(text, str):
            text = "".join(b.text for b in text if b.type == "text")
        notice_chars = origin.get("notice_chars", 0)
        if notice_chars:
            text = text[:-notice_chars]
        if not text:
            return ""
        value = json.loads(text) if origin.get("json") else text
        refs = self.add(origin, value, truncated=bool(notice_chars))
        if refs:
            self.offloaded[key] = refs
        return ",".join(refs)

    def output_origin(self, msg, block):
        if block.type != "text":
            return None
        record = self.retention.history.get(msg.id, {})
        return next((o for o in record.get("sources", ()) if o["source"][0] == "output"
                     and o["reply"] == msg.id and o.get("block_id") == block.id), None)

    def add_history_block(self, msg, block):
        """Store only the delivered text or object, with its original authorization lineage."""
        record = self.retention.history.get(msg.id, {})
        if origin := self.output_origin(msg, block):
            value = json.loads(block.text.removeprefix(follow_up_prefix()))
        elif block.text and (origin := record.get("message")):
            value = block.text
        else:
            return []
        return self.add(dict(origin, sources=record["sources"]), value)

    def offload_history_block(self, msg, block):
        for ref in self.add_history_block(msg, block):
            self.offloaded_text[ref] = (msg.id, block.id)

    def discard_since(self, index):
        """A proposed replacement must make progress before it becomes readable."""
        for entry in self.retention.refs[index:]:
            origin = entry["origin"]
            if "call" in origin:
                self.offloaded.pop((origin["reply"], origin["call"]), None)
            self.offloaded_text.pop(entry["ref"], None)
            del self.pending[entry["ref"]]
        del self.retention.refs[index:]

    async def allowed(self, entry, start=None, count=None):
        if not self.enabled:
            return False
        origin = entry["origin"]
        if not await self.retention.permitted(origin.get("sources", ())):
            return False
        return await self.retention.permitted(read_sources(origin, entry["ref"], start, count))

    async def directory(self, start=0):
        rows = []
        for entry in self.retention.refs[start:]:
            if await self.allowed(entry):
                origin = entry["origin"]
                rows.append(dict(ref=entry["ref"], unit=entry["unit"], total=entry["total"],
                                 path=entry["path"], truncated=entry["truncated"],
                                 origin=origin["source"], observed_at=origin["at"]))
        return rows

    async def read(self, arguments, key):
        return await self.attempt.internal_result("readback", key, self._read, arguments)

    async def _read(self, arguments, key):
        if arguments.keys() != {"ref", "start", "count"}:
            return UNAVAILABLE
        ref, start, count = (arguments[k] for k in ("ref", "start", "count"))
        if type(ref) is not str or type(start) is not int or start < 0 or type(count) is not int or count <= 0:
            return UNAVAILABLE
        entry = next((e for e in self.retention.refs if e["ref"] == ref), None)
        if not entry or not await self.allowed(entry, start, count) or not await self.accepted.can_read():
            return UNAVAILABLE
        if self.accepted.access is not None:
            await self.accepted.access.recheck()
        unit, total = entry["unit"], entry["total"]
        if start >= total and (start or total):
            return UNAVAILABLE
        maximum = 50 if unit == "row" else 16384
        if count > maximum:
            return dict(status="reduce_count", maximum=maximum)
        end = min(start + count, total)
        width = 1 if unit == "row" else SEGMENT
        first, last = start // width, max(0, end - 1) // width
        if entry["owner_run_id"] == self.attempt.run_id:
            parts = self.pending.get(ref, ())[first:last + 1]
        else:
            parts = await self.accepted.read_fragments(entry["owner_run_id"], ref, first, last)
        try:
            data = decode(parts, entry, start, end, first, last)
        except (TypeError, ValueError):
            return UNAVAILABLE
        if not await self.authorized_page(entry, arguments):
            return UNAVAILABLE
        origin = entry["origin"]
        page = dict(status="ok", ref=ref, origin=origin["source"], observed_at=origin["at"], unit=unit,
                    start=start, returned=len(data), total=total, partial=len(data) < total or entry["truncated"],
                    data=data)
        page = await self.fit_private_page(key, page)
        if page["status"] == "ok":
            self.readbacks[key] = (entry, arguments)
        return page

    async def fit_private_page(self, key, page):
        budget = budget_for(self.attempt)

        async def fits(candidate):
            return await budget.count(canonical_json(candidate)) <= budget.limit

        page = await fit(page, fits)
        if page["status"] == "ok":
            self.pages[key] = page
        return page

    async def authorized_page(self, entry, args):
        return (await self.accepted.can_read()
                and await self.allowed(entry, args["start"], args["count"]))

    def trim_reads(self, messages):
        """At the compression threshold, drop delivered pairs but keep new reads and adjacent business blocks."""
        if not self.sent:
            return messages
        self.trimmed.update(self.sent)
        for key in self.sent:
            self.readbacks.pop(key, None)
        self.sent.clear()
        return self.project(messages)

    def project(self, messages, *, save=False):
        # Leave SDK messages used by public history intact. Only shorten the model view and success snapshot.
        result = []
        for msg in messages:
            blocks = []
            for block in msg.content:
                if block.type == "text" and (msg.id, block.id) in self.offloaded_text.values():
                    continue
                if block.type in ("tool_call", "tool_result"):
                    key = msg.id, block.id
                    if key in self.attempt.internal_calls and (save or key in self.trimmed):
                        continue
                    if block.type == "tool_result" and isinstance(self.attempt.internal_calls.get(key), DiscoverCapabilities):
                        block = self.attempt.capabilities.receipt(key, block)
                    if key in self.sent and block.type == "tool_result":
                        # The SDK keeps the original page, which may exceed what actually fit on first delivery.
                        block = block.model_copy(update={"output": self.sent[key]})
                    if block.type == "tool_call" and (key in self.attempt.script_calls
                            or isinstance(self.attempt.internal_calls.get(key), SearchKnowledge)):
                        block = block.model_copy(update={"input": "{}"})
                    if key in self.offloaded and block.type == "tool_result":
                        refs = [ref for ref in self.offloaded[key] if ref not in self.hidden_refs]
                        marker = "已卸载" if save or not refs else "已卸载 " + ",".join(refs)
                        block = block.model_copy(update={"output": marker, "metadata": {}})
                blocks.append(block)
            if blocks or not msg.content:
                result.append(msg.model_copy(update={"content": blocks}))
        return result

    async def fit_pages(self, messages, fits):
        # Reserve feedback for all concurrent reads, then allocate whole items in call order.
        if not self.pages or await fits():
            return
        reads = []
        for msg in messages:
            for i, block in enumerate(msg.content):
                if block.type != "tool_result" or (msg.id, block.id) not in self.pages:
                    continue
                page = self.pages[msg.id, block.id]
                response = block.model_copy(update={"output": canonical_json(OVERSIZED)})
                msg.content[i] = response
                reads.append(((msg.id, block.id), response, page))
        for key, block, page in reads:
            async def page_fits(candidate):
                block.output = canonical_json(candidate)
                return await fits()

            fitted = await fit(page, page_fits)
            block.output = canonical_json(fitted)
            if fitted["status"] != "ok":
                self.pages.pop(key)
                self.readbacks.pop(key, None)

    async def before_send(self, messages):
        for msg in messages:
            for block in msg.content:
                if block.type != "tool_result":
                    continue
                key = msg.id, block.id
                if key in self.readbacks:
                    entry, args = self.readbacks[key]
                    if not await self.authorized_page(entry, args):
                        block.output = canonical_json(UNAVAILABLE)
                        self.readbacks.pop(key, None)
                    else:
                        origin = entry["origin"]
                        self.retention.reply_sources.extend(origin.get("sources", ()))
                        self.retention.reply_sources.extend(read_sources(origin, **args))
                if isinstance(self.attempt.internal_calls.get(key), (DiscoverCapabilities, SearchKnowledge)):
                    # Directory pages and lookup receipts are for this step only.
                    self.trimmed.add(key)
                elif key in self.attempt.internal_calls:
                    self.sent[key] = block.output
                    self.pages.pop(key, None)
