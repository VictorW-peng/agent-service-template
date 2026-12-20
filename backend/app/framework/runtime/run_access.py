"""Authority held by a single accepted attempt. No HTTP request or bearer token."""
import asyncio
from copy import deepcopy


from .contracts import AccessTarget, Source, canonical_json
from .errors import AccessDenied, AccessUnavailable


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
        self._lock = asyncio.Lock()
        self._used = {}
        self._bindings = {}
        self.failure = None
        self.invalidated = asyncio.Event()
        self.on_failure = None

    @property
    def principal(self):
        return self.access.principal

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
        # Only returned results depend on a live application binding. A transport
        # timeout may mark a service offline without revoking user permissions.
        for item in self.sources:
            if (item.kind == "tool" and item.origin_run_id == self.run_id
                    and item.source == source and item.initiator == initiator):
                self._bindings[item] = available

    async def recheck(self, *, sending=None):
        self.check_active()
        async with self._lock:
            self.check_active()
            admission = True
            send_permit = None
            try:
                async with asyncio.timeout(self.access.timeout):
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
                    # A catalog notification may arrive during any awaited decision.
                    if any(not available(source) for source, available in self._bindings.items()):
                        raise AccessDenied()
            except AccessDenied:
                self.invalidate(AccessDenied, admission=admission)
            except (AccessUnavailable, TimeoutError):
                self.invalidate(AccessUnavailable, admission=admission)
            self.check_active()
            return send_permit

    @property
    def sources(self):
        return tuple(dict.fromkeys(source for source, _ in self._used))

    async def require(self, kind, source, *, initiator, arguments, delegated=False):
        target = self.target(kind, source, initiator=initiator, arguments=arguments)
        await self.recheck()
        try:
            permit = await self.access.require(target)
        except AccessUnavailable:
            self.invalidate(AccessUnavailable)
            raise
        self.check_active()
        if delegated and not permit.public and not permit.delegation:
            raise AccessDenied()
        self.remember(target, permit)
        return permit

    async def adopt(self, sources, *, available):
        """Register the whole snapshot only after every original scope passes."""
        await self.recheck()
        if not all(map(available, sources)):
            return False
        pending = {}
        try:
            async with asyncio.timeout(self.access.timeout):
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
        except (AccessUnavailable, TimeoutError):
            self.invalidate(AccessUnavailable)
            raise AccessUnavailable() from None
        if not all(map(available, sources)):
            return False
        self._bindings.update(dict.fromkeys(sources, available))
        self._used.update(pending)
        return True
