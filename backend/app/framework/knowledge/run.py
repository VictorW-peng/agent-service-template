"""Per-run knowledge selection. Only the request assembler reads temporary text."""
import re
from hashlib import blake2b
from uuid import uuid4

from ..runtime.contracts import Citation, Hit, KnowledgeResult, Outcome
from ..runtime.errors import KNOWLEDGE_MESSAGES as MESSAGES
from ..runtime.errors import AccessUnavailable, AuditUnavailable, IncompleteModelReply, valid_public_text
from .weknora import LibraryResult


def validate_search(query, libraries, allowed):
    if not valid_public_text(query) or len(query.strip()) > 16000:
        raise ValueError("Invalid knowledge query")
    if not isinstance(libraries, (tuple, list)) or any(name not in allowed for name in libraries):
        raise ValueError("Invalid knowledge libraries")
    return query.strip(), tuple(libraries)


def select_all(result):
    return [hit.number for hit in result.items]


class CitedText:
    """Validate a step's prose across deltas and intervening thinking blocks."""
    marker = re.compile(r"\[([+-]?[0-9]+)\]")
    incomplete = re.compile(r"(?<!`)`+\Z|\[[+-]?[0-9]*\Z")

    def __init__(self, available, start):
        self.available = available
        self.start = start
        self.pending = ""
        self.previous = ""
        self.code_start = None
        self.deferred = []
        self.invalid = False
        self.used = {}
        self.parts = []

    def _prose(self, text):
        def replace(match):
            token = match.group(1)
            before = text[match.start() - 1] if match.start() else self.previous
            if token == "0" and before.isascii() and (before.isalnum() or before == "_"):
                return match[0]
            if token not in self.available:
                self.invalid = True
                return ""
            number, source = self.available[token]
            self.used[number] = source
            return match[0]

        if visible := self.marker.sub(replace, text):
            self.parts.append(visible)
        # A removed marker must not turn the next [0] into an array index.
        self.previous = text[-1]

    def _resolve_unclosed(self):
        # The unmatched opener was literal. A different pair can start in
        # the streamed prefix and close after the first ambiguous number.
        parts = self.parts[self.code_start + 1:]
        streamed = len(parts)
        parts.extend(self.deferred)
        last = {len(part): i for i, part in enumerate(parts) if part.startswith("`")}
        width = 0
        for i, part in enumerate(parts):
            if part.startswith("`"):
                if width == len(part):
                    width = 0
                elif not width and i < last[len(part)]:
                    width = len(part)
            if i < streamed:
                continue
            if width:
                self.parts.append(part)
            else:
                self._prose(part)
        self.deferred.clear()

    def append(self, delta, *, final=False):
        text, self.pending = self.pending + delta, ""
        if tail := self.incomplete.search(text):
            if not final:
                self.pending = tail[0]
                text = text[:tail.start()]
            elif tail[0].startswith("["):
                self.invalid = True
                text = text[:tail.start()]

        start = len(self.parts)
        for part in re.split(r"(`+)", text):
            if not part:
                continue
            if part.startswith("`"):
                if self.code_start is None:
                    self.code_start = len(self.parts)
                elif part == self.parts[self.code_start]:
                    self.code_start = None
                    self.parts.extend(self.deferred)
                    self.deferred.clear()
            if self.deferred:
                self.deferred.append(part)
                continue
            if self.code_start is not None and (marker := self.marker.search(part)):
                # Stream up to the first ambiguous number. Only a matching
                # delimiter can establish that the number belongs to code.
                self.deferred.append(part[marker.start():])
                part = part[:marker.start()]
            if part:
                self._prose(part)

        if final and self.deferred:
            self._resolve_unclosed()
        return "".join(self.parts[start:])


class RunKnowledge:
    def __init__(self, service, access, plan, *, invocation, emit, check_budget):
        self.service = service
        self.config = service.config
        self.access = access
        self.plan = plan
        self.invocation = invocation
        self.emit = emit
        self.check_budget = check_budget
        self.automatic = plan.mode in ("auto", "combined")
        self.strict = plan.evidence == "required"
        self._numbers = {}
        self.selected = {}
        self.truncated = False
        self.window_limited = False
        self.current = frozenset()
        self.step = None
        self.available = {}
        self.sent = {}
        self.outcomes = {name: Outcome(None, "not_queried") for name in plan.required}
        self.discovery_gaps = {}
        self.successful = set()
        self.step_ready = False
        self.suppressed_until = {}
        self.blocks = {}
        self.field_citations = {}
        self.invalid_fields = False

    async def readable(self):
        """Discovery only, without registering grants for ongoing use."""
        names = []
        gaps = {}
        for name in self.plan.libraries:
            try:
                scope = await self.access.knowledge_scope(self.config.libraries[name].id, name)
                status = self.service.status(name) if scope else "denied"
            except AccessUnavailable:
                self.access.check_active()
                status = "access_unavailable"
            if status == "enabled":
                names.append(name)
                continue
            gaps[name] = Outcome(None, status)
        # Refresh discovery notices without overwriting actual search results.
        self.discovery_gaps = {name: gap for name, gap in gaps.items()
                               if not names or self.strict or name in self.plan.required}
        return tuple(names)

    async def prequery(self, question):
        if self.automatic:
            self.automatic = False
            await self.search(self.plan.query or question, for_model=select_all)

    async def _lookup(self, call, name, query):
        library_id = self.config.libraries[name].id
        try:
            # Binding diagnostics are visible only to readers, even without a dispatch.
            if call.basis is None or self.service.status(name) != "enabled":
                if not await self.access.knowledge_scope(library_id, name):
                    return LibraryResult("denied")
            if call.basis is None:
                try:
                    await call.prepare("restricted")
                except AuditUnavailable:
                    call.record("not_sent", reason="audit_unavailable")
                    raise
            if (status := self.service.status(name)) != "enabled":
                return LibraryResult(status)
            scope = await self.access.use_knowledge(library_id, name)
        except AccessUnavailable:
            self.access.check_active()
            return LibraryResult("access_unavailable")
        if not scope:
            return LibraryResult("denied")
        if (status := self.service.status(name)) != "enabled":
            return LibraryResult(status)
        self.check_budget()
        if not call.dispatched:
            call.dispatch()
        result = await self.service.search(name, query, scope)
        await self.access.recheck()
        self.check_budget()
        return result

    def _register(self, name, result, items, remaining):
        # No await while assigning numbers. Compare the full text before truncation.
        status = result.status
        truncated = result.truncated
        for chunk in result.chunks:
            source = chunk.source
            key = self.config.libraries[name].id, chunk.key
            digest = blake2b(chunk.text.encode()).digest()
            number, original = self._numbers.setdefault(key, (len(self._numbers) + 1, digest))
            if digest != original:
                status = "unavailable"
                continue
            if number in items:
                continue
            limit = self.config.max_chunk_chars
            if remaining is not None:
                if not remaining or len(items) == self.config.match_count:
                    truncated = True
                    continue
                limit = min(limit, remaining)
            text = chunk.text[:limit]
            if remaining is not None:
                remaining -= len(text)
            truncated |= len(text) < len(chunk.text)
            items[number] = Hit(number, text, source)
        visible = name if status not in ("denied", "access_unavailable") else None
        outcome = Outcome(visible, status, truncated)
        if outcome.successful:
            self.successful.add(name)
        self.discovery_gaps.pop(name, None)
        self.outcomes[name] = outcome
        return outcome, remaining

    async def search(self, query, *, libraries=None, for_model=None, invocation=None) -> KnowledgeResult:
        self.check_budget()
        call = invocation or self.invocation("search_knowledge", "business", "knowledge")
        progress = dict(invocation_id=call.invocation_id, tool_call_id=uuid4().hex, name=call.name,
                        reply_id=None, initiator=call.initiator, source=call.source)
        # Automatic and model retrieval must defer the global limit until required libraries are ranked.
        remaining = None if for_model is select_all else self.config.max_total_chars
        if remaining is not None:
            try:
                query, libraries = validate_search(
                    query, self.plan.libraries if libraries is None else libraries, self.plan.libraries)
            except ValueError:
                await call.finish("invalid_arguments")
                raise
        outcomes = []
        items = {}
        transport_error = False
        try:
            if invocation is None:
                await self.emit("tool.started", {**progress, "_entry_id": call.invocation_id + "/tool.started"})
            for name in self.plan.libraries:
                if libraries is None or name in libraries:
                    result = await self._lookup(call, name, query)
                    transport_error |= result.transport_error
                    outcome, remaining = self._register(name, result, items, remaining)
                    outcomes.append(outcome)
            batch = [o.status for o in outcomes]
            if not call.dispatched:
                if "access_unavailable" in batch:
                    call.record("access_unavailable")
                elif "denied" in batch:
                    call.record("denied")
                else:
                    call.record("not_sent")
            elif "timeout" in batch:
                call.record("unknown", reason="timeout")
            elif transport_error:
                call.record("unknown", reason="transport_error")
            else:
                call.record("success" if all(o.successful for o in outcomes) else "failed")
        finally:
            await call.finish()
        if invocation is None:
            await self.emit("tool.finished", {
                **progress, "_entry_id": call.invocation_id + "/tool.finished",
                "status": call.status, "output": {"count": len(items), "statuses": batch},
            })
        await self.access.recheck()
        self.check_budget()
        result = KnowledgeResult(tuple(outcomes), tuple(items.values()))
        if for_model is not None:
            numbers = tuple(for_model(result))
            if any(type(n) is not int or n not in items for n in numbers):
                raise ValueError("Invalid knowledge selection")
            # Keep binding and upstream order within a batch. Recent batches come first.
            chosen = {n: hit for n, hit in items.items() if n in numbers}
            self.selected = chosen | {n: hit for n, hit in self.selected.items() if n not in chosen}
        return result

    @property
    def required_met(self):
        return self.successful.issuperset(self.plan.required)

    def required_gaps(self):
        outcomes = self.outcomes | self.discovery_gaps
        return tuple(outcomes[name].status for name in self.plan.required if name not in self.successful)

    def verify_text(self, reply, index, delta):
        if not self.step_ready:
            self.suppressed_until[reply] = index + 1
            return ""
        key = self.step, reply
        if key not in self.blocks:
            self.blocks[key] = CitedText(self.available, index)
        visible = self.blocks[key].append(delta)
        return "" if self.strict else visible

    def finish_step(self, reply):
        block = self.blocks.get((self.step, reply))
        if block is None:
            return ""
        visible = block.append("", final=True)
        return "" if self.strict else visible

    def finalize_text(self, reply, start, saved_blocks):
        """Return the public answer and only the part still waiting to be emitted."""
        # A business lookup can satisfy the requirement without an SDK tool boundary.
        start = max(start, self.suppressed_until.get(reply, 0))
        saved_text = "".join(saved_blocks[start:])
        extra = ""
        if not self.step_ready and self.required_met:
            extra = "必查资料在回答生成后才取得，请重新提问。"
        elif self.strict and self.step_ready:
            self.blocks = {key: block for key, block in self.blocks.items()
                           if key[1] == reply and block.start >= start}
            if not saved_text.strip():
                # A validated structured result may have no accompanying prose.
                self.blocks.clear()
            elif self.invalid_markers() or not any(block.used for block in self.blocks.values()):
                self.blocks.clear()
                extra = "无法核验回答所需的文档依据，请补充资料。"
        answer = "".join(part for block in self.blocks.values() for part in block.parts)
        if self.strict and answer and answer != saved_text:
            raise IncompleteModelReply("Saved knowledge answer differs from the verified reply")
        suffix = self.notice() + extra
        if answer and suffix:
            suffix = "\n\n" + suffix
        answer += suffix
        return answer, answer if self.strict else suffix

    def invalid_markers(self):
        return any(block.invalid for block in self.blocks.values())

    def bind_fields(self, value, has_field):
        """Check the serialized result against this generation step before receipting it."""
        if not self.step_ready:
            return "必须先成功查询必查知识库，再生成业务对象。"
        if not isinstance(value["result"], dict):
            return "业务结果必须序列化为 JSON 对象。"
        paths = {}
        invalid = False
        covered = set()
        for item in value["citations"]:
            path = item["path"]
            if not item["numbers"] or not has_field(value["result"], path):
                invalid = True
                continue
            for number in item["numbers"]:
                if str(number) not in self.available:
                    invalid = True
                    continue
                paths.setdefault(number, {})[path] = None
                covered.add(path)
        if self.strict and (invalid or not covered or not covered.issuperset(self.plan.fields)):
            return "请修正字段引用，使用本步收到的资料编号，并覆盖所有要求的字段。"
        self.field_citations = {
            n: Citation(number=n, paths=tuple(fields), **vars(self.available[str(n)][1]))
            for n, fields in paths.items()
        }
        self.invalid_fields = invalid

    def citations(self):
        used = self.field_citations.copy()
        for block in self.blocks.values():
            for n, source in block.used.items():
                if n not in used:
                    used[n] = Citation(number=n, **vars(source))
        return tuple(used[n] for n in sorted(used))

    def delivery(self, answer, citations):
        origins = {str(c.number): dict(instance=self.config.base_url, library_id=self.config.libraries[c.library].id)
                   for c in citations}
        return dict(answer=answer, citations=[c.public() for c in citations], origins=origins)

    def notice(self):
        outcomes = (self.outcomes | self.discovery_gaps).values()
        messages = dict.fromkeys(MESSAGES[o.status] for o in outcomes if o.status in MESSAGES)
        if not self.required_met and all(o.status != "not_queried" for o in outcomes):
            messages["必查知识库未查成功，无法给出结论。"] = None
        if self.truncated or any(o.truncated for o in self.outcomes.values()):
            messages["部分知识片段已截短或省略。"] = None
        if self.window_limited:
            messages["模型窗口不足，部分知识片段未提供。"] = None
        if self.invalid_markers() or self.invalid_fields:
            messages["部分知识引用无效，已省略。"] = None
        return "".join(messages)

    def candidates(self):
        ordered = sorted(self.selected.values(), key=lambda h: h.source.library not in self.plan.required)
        remaining = self.config.max_total_chars
        rows = []
        for hit in ordered[:self.config.match_count]:
            if not remaining:
                break
            text = hit.text[:remaining]
            self.truncated |= len(text) < len(hit.text)
            rows.append(dict(number=hit.number, text=text, source=hit.source.public()))
            remaining -= len(text)
        self.truncated |= len(rows) < len(ordered)
        return rows

    def delivered(self, step, numbers):
        self.step = step
        self.step_ready = self.required_met
        self.current = self.sent[step] = numbers
        # Pin the source seen by this step even if a later lookup repeats its number.
        self.available = {str(n): (n, self.selected[n].source) for n in numbers}
