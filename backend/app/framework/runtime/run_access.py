"""Authority held by a single accepted attempt. No HTTP request or bearer token."""
import asyncio
from contextlib import asynccontextmanager, nullcontext
from copy import deepcopy
from hashlib import sha256

from .access import access_timeout, covers_knowledge
from .contracts import AccessTarget, Source, canonical_json
from .errors import AccessDenied, AccessUnavailable


def requires_reuse(sources):
    # Object-bound conclusions retain ADR 0019's delivered-turn semantics.
    # A separate tool/data scope also protects answers derived from it.
    objects = {(s.origin_run_id, s.scope_ref) for s in sources if s.kind == "object"}
    return any(s.kind in ("tool", "data") and not s.public
               and (s.origin_run_id, s.scope_ref) not in objects for s in sources)


async def authorize_object(access, context, session_id=None, *, object_type=None):
    if context is None:
        return None
    return await access.require(AccessTarget(
        app_id=access.owner.app_id, kind="object", source=(object_type,),
        context=context, session_id=session_id,
    ))


def for_run(access, *, session_id, run_id, context, permit, object_type=None):
    run = BoundAccess(access, session_id, run_id, context)
    if context is not None:
        if permit is None or not object_type:
            raise AccessDenied()
        run.remember(run.target("object", (object_type,)), permit)
    return run


class BoundAccess:
    def __init__(self, access, session_id, run_id, context):
        self.access = access
        self.session_id = session_id
        self.run_id = run_id
        self._context = deepcopy(context)
        self._registration_lock = asyncio.Lock()
        self._used = {}
        self._knowledge = {}
        self._bindings = {}
        self.failure = None
        self.invalidated = asyncio.Event()
        self.on_failure = None
        self._thinking_call = 0
        self._thinking = None
        self.authorization_deadline = 0.0

    def begin_thinking(self, reply, request):
        """Replace the previous call's grant, including on a non-public request."""
        self._thinking = None
        self._thinking_call += 1
        if request is None:
            return None
        identity = canonical_json([self.run_id, reply, self._thinking_call]).encode()
        proof = "v1:" + sha256(identity + b"\0" + request).hexdigest()
        self._thinking = (reply, proof, self.sources)
        return proof

    def end_thinking(self, proof):
        if self._thinking is not None and self._thinking[1] == proof:
            self._thinking = None

    def allows_thinking(self, reply, proof):
        self.check_active()
        return self._thinking == (reply, proof, self.sources)

    @property
    def owner(self):
        return self.access.owner

    @property
    def login(self):
        return self.access.login

    @property
    def principal(self):
        return self.access.principal

    async def knowledge_scope(self, library_id, name):
        self.check_active()
        key = library_id, name
        try:
            scope = await self.access.knowledge_scope(library_id, name, self._context)
        except AccessUnavailable:
            if key in self._knowledge:
                self.invalidate(AccessUnavailable)
            raise
        if key in self._knowledge and not covers_knowledge(scope, self._knowledge[key]):
            self.invalidate(AccessDenied)
        self.check_active()
        return scope

    async def use_knowledge(self, library_id, name):
        """Keep first reads outside the shared deadline and the reusable manifest."""
        key = library_id, name
        scope = await self.knowledge_scope(*key)
        if scope:
            async with self._batch(register=(key, scope)) as current:
                return current

    def release_knowledge(self):
        self._knowledge.clear()

    def target(self, kind, source, *, initiator=None, arguments=None):
        return AccessTarget(app_id=self.access.owner.app_id, kind=kind, source=source,
                            initiator=initiator, arguments=deepcopy(arguments),
                            context=deepcopy(self._context), session_id=self.session_id,
                            run_id=self.run_id)

    def check_active(self):
        if self.failure:
            raise self.failure()

    def invalidate(self, reason, *, admission=False):
        if not self.failure:
            self.failure = reason
            self.invalidated.set()
            if self.on_failure:
                self.on_failure(reason, admission)

    def remember(self, target, permit):
        self.check_active()
        source = Source(kind=target.kind, source=target.source, initiator=target.initiator,
                        origin_run_id=self.run_id, public=permit.public, scope_ref=permit.scope_ref)
        self._used[source, canonical_json(target.arguments)] = deepcopy(target)

    def track_tool(self, source, initiator, available):
        for item in self.sources:
            if (item.kind == "tool" and item.origin_run_id == self.run_id
                    and item.source == source and item.initiator == initiator):
                self._bindings[item] = available

    @asynccontextmanager
    async def _batch(self, sending=None, *, register=None):
        """One deadline covers admission, all in-use sources and the new decision."""
        self.check_active()
        admission = False
        reviewing = True
        send_permit = None
        try:
            async with access_timeout(self.access.timeout):
                # Only registration replaces a grant. Delivery, persistence
                # and periodic checks each need a fresh, independent decision.
                async with self._registration_lock if register else nullcontext():
                    self.check_active()
                    admission = True
                    await self.access.admit()
                    admission = False
                    for (source, arguments), target in tuple(self._used.items()):
                        self.check_active()
                        current = await self.access.require(target)
                        if source.public and not current.public:
                            raise AccessDenied()
                        if target.kind != "reuse" and source.scope_ref != current.scope_ref:
                            raise AccessDenied()
                        if target.kind == "tool" and sending == (target.source, target.initiator, arguments):
                            send_permit = current
                    for key in tuple(self._knowledge):
                        current = await self.knowledge_scope(*key)
                        if register and register[0] == key:
                            # Use the latest grant even if another search registered it first.
                            register = key, current
                    # A catalog notification may arrive during any awaited decision.
                    if any(not available(source) for source, available in self._bindings.items()):
                        raise AccessDenied()
                    if register:
                        key, send_permit = register
                        self._knowledge[key] = send_permit
                self.check_active()
                reviewing = False
                self.authorization_deadline = asyncio.get_running_loop().time() + self.access.recheck_seconds
                yield send_permit
        except AccessDenied:
            # A first denial of a new target does not revoke previous grants.
            if reviewing:
                self.invalidate(AccessDenied, admission=admission)
            raise
        except (AccessUnavailable, TimeoutError):
            self.invalidate(AccessUnavailable, admission=admission)
            self.check_active()
        self.check_active()

    async def recheck(self, *, sending=None):
        async with self._batch(sending) as permit:
            return permit

    @property
    def sources(self):
        return tuple(dict.fromkeys(source for source, _ in self._used))

    @property
    def restricted(self):
        return any(not source.public for source, _ in self._used)

    @property
    def requires_reuse(self):
        return requires_reuse(self.sources)

    def allows_tool_origin(self, run_id, source):
        # Development sessions have no persisted access manifest.
        return self.access.decide is None or any(
            item.kind == "tool" and item.initiator == "model"
            and item.origin_run_id == run_id and item.source == source
            for item in self.sources
        )

    async def require(self, kind, source, *, initiator, arguments, delegated=False):
        target = self.target(kind, source, initiator=initiator, arguments=arguments)
        async with self._batch():
            permit = await self.access.require(target)
        if delegated and not permit.public and not permit.delegation:
            raise AccessDenied()
        self.remember(target, permit)
        return permit

    async def adopt(self, sources, *, available):
        """Register the whole snapshot only after every original scope passes."""
        pending = {}
        try:
            async with self._batch():
                if not all(map(available, sources)):
                    return False
                for source in sources:
                    target = AccessTarget(app_id=self.access.owner.app_id, kind="reuse",
                                          source=(source.kind, *source.source), initiator=source.initiator,
                                          origin_run_id=source.origin_run_id, scope_ref=source.scope_ref,
                                          session_id=self.session_id, run_id=self.run_id)
                    permit = await self.access.require(target)
                    self.check_active()
                    if source.public and not permit.public:
                        return False
                    pending[source, None] = target
        except AccessDenied:
            self.check_active()
            return False
        if not all(map(available, sources)):
            return False
        self._bindings.update(dict.fromkeys(sources, available))
        self._used.update(pending)
        return True
