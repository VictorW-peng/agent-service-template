import asyncio
import logging
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace

from ..config.settings import timeout_seconds
from .audit import audit_logger
from .diagnostics import catalog_log
from .mcp_transport import DiscoveryTiming, MCPTransport, transient_transport_error, transport_timeout
from .nacos import Binding, Endpoint, InvalidBindingConfig, NacosRegistry, RegistryError
from .policy import Target, authorized, match
from .runtime import RunTools

logger = logging.getLogger(__name__)


def _reason(exc):
    if isinstance(exc, RegistryError):
        return "registry_error"
    if transport_timeout(exc):
        return "timeout"
    if transient_transport_error(exc):
        return "connection_error"
    return "transport_error"


def _transient(exc):
    return isinstance(exc, TimeoutError) or isinstance(exc, RegistryError) and getattr(exc, "transient", False)


@dataclass
class Service:
    binding: Binding
    static_endpoint: Endpoint | None = None
    watch: object | None = None
    endpoint: Endpoint | None = None
    targets: dict[str, Target] = field(default_factory=dict)
    pending: asyncio.Task | None = None
    checking: asyncio.Task | None = None
    candidates: list[Endpoint] = field(default_factory=list)
    epoch: int = 0
    retry: bool = False
    dirty: bool = False
    notified: bool = False
    verified: bool = False
    list_failed: bool = False
    failure: tuple[str, str] | None = field(default=None, repr=False)
    failures: int = 0
    skip_retries: int = 0

    def log(self, status, reason=None, *, timing=None, level=logging.WARNING):
        catalog_log(logger, self.binding.source, reason, binding=self.binding,
                    status=status, timing=timing, level=level)


class Catalog:
    def __init__(self, registry, transport, discovery_timeout, call_timeout, registry_timeout=5):
        self.registry = registry
        self.transport = transport
        self.allow_tool = None
        self.validate_policy = None
        self.starting = False
        self.static_names = frozenset()
        self.services: dict[str, Service] = {}
        self.discovery_timeout = discovery_timeout
        self.registry_timeout = registry_timeout
        self.call_timeout = call_timeout
        self.policy_failed = False
        self.resync = False
        self.retry_policy = False
        self.policy_watch = None
        self.policy_task = None
        self.revision = 0
        self.applied_revision = 0
        self.closed = False
        self.tasks = set()
        self.retiring = set()

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def binding_for(self, service):
        state = self.services.get(service)
        return state.binding if state else None

    def unavailable(self):
        if self.policy_failed:
            yield "远程工具配置暂不可用"
        for name, state in self.services.items():
            binding = state.binding
            if state.endpoint is None:
                if binding.model_tools != frozenset() and binding.tools != frozenset():
                    yield binding.description or name
                continue
            approved = binding.tools if binding.tools is not None else state.endpoint.schemas.keys()
            missing = set(approved) - state.targets.keys()
            if binding.model_tools is not None:
                missing.intersection_update(binding.model_tools)
            yield from sorted(missing)

    async def policy_changed(self, event="changed"):
        if self.closed:
            return
        catalog_log(audit_logger, "nacos", status=event, level=logging.INFO)
        if event == "disconnected":
            self.resync = True
            catalog_log(logger, "nacos", "configuration_disconnected", status="retained")
            return
        if event == "reconnected":
            self.resync = True
        self.revision += 1
        self.ensure_policy_read()

    def ensure_policy_read(self):
        if self.policy_task is None or self.policy_task.done():
            self.policy_task = self.spawn(self.read_policy())
        return self.policy_task

    async def wait_for_check(self, check):
        # A caller timing out must not cancel a check shared with other callers.
        _, pending = await asyncio.wait([check], timeout=self.registry_timeout)
        if pending:
            return False
        check.result()
        return True

    async def verify_policy(self):
        # Listener failures can be silent. Share one authoritative read across callers.
        if not await self.wait_for_check(self.ensure_policy_read()):
            self.resync = True
            catalog_log(logger, "nacos", "policy_timeout", status="retained")

    def checked_binding(self, binding, position):
        invalid = set()
        if self.validate_policy is not None:
            for index, (name, ref) in enumerate(binding.policies.items(), 1):
                try:
                    self.validate_policy(binding, name, ref)
                except ValueError as exc:
                    if self.starting:
                        message = f"{binding.source} service entry {position}: policies entry {index}"
                        raise ValueError(f"{message}: {exc}") from None
                    invalid.add(name)
        if invalid:
            catalog_log(logger, binding.source, "invalid_policy", binding=binding, status="disabled")
            return replace(binding, policies={k: v for k, v in binding.policies.items() if k not in invalid},
                           invalid_policies=binding.invalid_policies.union(invalid))
        return binding

    async def read_policy(self):
        timing = DiscoveryTiming("nacos_config")
        try:
            async with asyncio.timeout(self.registry_timeout):
                if self.policy_watch is None:
                    self.policy_watch = await self.registry.watch_bindings(self.policy_changed)
                while True:
                    revision = self.revision
                    try:
                        bindings = await self.registry.read_bindings()
                    except Exception:
                        if revision != self.revision:
                            continue
                        raise
                    if revision == self.revision:
                        break
        except Exception as exc:
            if self.starting and isinstance(exc, InvalidBindingConfig):
                raise ValueError(f"nacos: {exc}") from None
            if not _transient(exc):
                self.apply_bindings({})
            self.policy_failed = not self.registry_bindings()
            self.resync = True
            self.retry_policy = getattr(exc, "retryable", True)
            catalog_log(logger, "nacos", _reason(exc), status="failed", timing=timing)
            return
        self.policy_failed = self.retry_policy = False
        if self.starting and getattr(bindings, "errors", None):
            raise ValueError(bindings.errors[0])
        for name in self.static_names.intersection(getattr(bindings, "declared", bindings)):
            if name in self.services:
                self.remove_service(name)
                catalog_log(logger, "nacos", "conflicting_sources", status="disabled")
        bindings = {name: self.checked_binding(binding, position)
                    for position, (name, binding) in enumerate(bindings.items(), 1) if name not in self.static_names}
        if self.applied_revision == self.revision and not self.resync:
            # Routine checks must not retry unrelated offline or denied services.
            if bindings == self.registry_bindings():
                return
            self.revision += 1
        self.applied_revision = self.revision
        self.apply_bindings(bindings)
        self.resync = False
        catalog_log(audit_logger, "nacos", status="applied", level=logging.INFO)

    def audit_service(self, state, event):
        catalog_log(audit_logger, state.binding.source, status=event, binding=state.binding, level=logging.INFO)

    def registry_bindings(self):
        return {name: state.binding for name, state in self.services.items() if state.static_endpoint is None}

    def remove_service(self, name):
        state = self.services.pop(name)
        state.epoch += 1
        state.targets.clear()
        self.audit_service(state, "removed")
        task = asyncio.create_task(self.retire(state))
        self.retiring.add(task)
        task.add_done_callback(self.retiring.discard)

    def apply_bindings(self, bindings):
        for name, state in list(self.services.items()):
            if state.static_endpoint is not None:
                continue
            binding = bindings.get(name)
            if binding is None or binding.version != state.binding.version:
                self.remove_service(name)
        for name, binding in bindings.items():
            state = self.services.get(name)
            if state is None:
                state = self.services[name] = Service(binding)
                self.refresh(state)
                continue
            if state.binding != binding:
                self.restrict(state, binding)
                self.audit_service(state, "restricted")
            elif not self.resync and state.endpoint is not None:
                continue
            if state.watch is None:
                state.epoch += 1
                state.dirty = True
                self.refresh(state)
            else:
                self.recheck(state, notified=True)

    def restrict(self, state, binding):
        previous = state.binding
        state.binding = binding
        state.verified = False
        state.candidates = []
        if not previous.same_credentials(binding):
            state.endpoint = None
            state.targets.clear()
            return
        # New permissions become visible only after both registration and listing succeed.
        retained = {}
        for name, target in state.targets.items():
            if (binding.tools is not None and name not in binding.tools
                    or name in binding.invalid_policies or previous.policy_version(name) != binding.policy_version(name)):
                continue
            if binding.model_tools is not None and name not in binding.model_tools:
                target = replace(target, binding=binding)
            retained[name] = target
        state.targets = retained

    async def retire(self, state):
        if state.pending is not None:
            await asyncio.gather(state.pending, return_exceptions=True)
        await self.unsubscribe(state.watch)

    async def unsubscribe(self, watch):
        if watch is not None:
            try:
                await watch.aclose()
            except Exception:
                catalog_log(logger, "nacos", "unsubscribe_failed")

    def contract_changed(self, target):
        state = self.services.get(target.binding.name)
        if state is None or state.static_endpoint is None or not authorized(self, target, "business"):
            return
        state.epoch += 1
        changed = target.definition.name
        state.targets = {name: item for name, item in state.targets.items()
                         if name != changed and item.endpoint.receipt_tool != changed}
        state.retry = True
        self.audit_service(state, "contract_changed")

    def offline(self, state, exc, timing):
        state.epoch += 1
        state.endpoint = None
        state.candidates = []
        state.targets.clear()
        state.list_failed = False
        state.retry = getattr(exc, "retryable", True)
        # Keep the existing recovery key private. Distinct failures can share a log category.
        failure = (timing.stage, str(exc) if isinstance(exc, RegistryError) else type(exc).__name__)
        if state.failure != failure:
            self.audit_service(state, "offline")
            state.failure = failure
            state.failures = 0
        state.failures += 1
        # One, two, then four recovery ticks. Registration notifications bypass the delay.
        state.skip_retries = 2 ** min(state.failures - 1, 2) - 1
        if state.failures == 1 or state.failures % 5 == 0:
            state.log("failed", _reason(exc), timing=timing)

    def recheck(self, state, *, notified=False):
        if notified:
            state.epoch += 1
            state.notified = True
        if state.checking is None or state.checking.done():
            state.checking = self.spawn(self.check_registration(state))
        return state.checking

    async def check_registration(self, state):
        while self.services.get(state.binding.name) is state:
            epoch = state.epoch
            timing = DiscoveryTiming("nacos_resolve")
            try:
                async with asyncio.timeout(self.registry_timeout):
                    candidates = await self.registry.resolve(state.binding)
            except Exception as exc:
                if state.epoch != epoch:
                    continue
                state.notified = False
                if _transient(exc) and state.endpoint is not None:
                    state.retry = True
                    state.verified = False
                    state.log("retained", _reason(exc), timing=timing)
                else:
                    self.offline(state, exc, timing)
                return
            if state.epoch != epoch:
                continue
            state.log("verified", timing=timing, level=logging.DEBUG)
            state.retry = state.list_failed
            state.verified = True
            changed = state.endpoint not in candidates
            if changed:
                state.epoch += 1
                state.endpoint = None
                # A live AI connection may revoke tools during a policy outage.
                # Keep only previously approved calls still valid on this registration.
                state.targets = {
                    name: target for name, target in state.targets.items()
                    if self.resync and any(target.matches(state.binding, endpoint) for endpoint in candidates)
                }
            if changed or state.notified:
                state.notified = False
                state.candidates = candidates
                state.dirty = True
                self.refresh(state)
            return

    def refresh(self, state):
        if state.pending is None or state.pending.done():
            state.pending = self.spawn(self._refresh(state))
        return state.pending

    async def _refresh(self, state):
        while self.services.get(state.binding.name) is state:
            state.dirty = False
            await self.discover(state)
            if not state.dirty:
                return

    async def subscribe(self, state):
        binding = state.binding
        watch = None

        async def changed(event="changed"):
            if self.closed or watch is None or self.services.get(binding.name) is not state:
                return
            self.audit_service(state, event)
            if event == "disconnected":
                state.verified = False
                state.log("disconnected", "subscription_disconnected")
            else:
                self.recheck(state, notified=True)

        key = (self.registry.namespace, binding.name, binding.version)
        watch = await self.registry.watch_service(key, changed)
        state.watch = watch

    async def discovery_candidates(self, state, epoch, timing):
        if state.static_endpoint is not None:
            return [state.static_endpoint]
        binding = state.binding
        async with asyncio.timeout(self.registry_timeout):
            if state.watch is None:
                await self.subscribe(state)
            endpoint = state.endpoint
            candidates = [endpoint] if endpoint is not None else state.candidates
            if not candidates:
                timing.enter("nacos_resolve")
                candidates = await self.registry.resolve(binding)
                if epoch != state.epoch:
                    return
                state.verified = True
            if not candidates:
                raise RegistryError("no active endpoint", retryable=True)
        return candidates

    async def discover(self, state):
        binding = state.binding
        epoch = state.epoch
        timing = DiscoveryTiming("static" if state.static_endpoint else "nacos_subscribe")
        try:
            candidates = await self.discovery_candidates(state, epoch, timing)
            if not candidates:
                return
            async with asyncio.timeout(self.discovery_timeout) as budget:
                for index, candidate in enumerate(candidates):
                    remaining = budget.when() - asyncio.get_running_loop().time()
                    try:
                        async with asyncio.timeout(remaining / (len(candidates) - index)):
                            with timing.listing():
                                listed = await self.transport.list_tools(candidate)
                    except Exception:
                        if index + 1 == len(candidates):
                            raise
                        continue
                    endpoint = candidate
                    break
                timing.enter("contract")
                if state.static_endpoint is not None:
                    schemas = {tool.name: tool.input_schema for tool in listed if tool.name in binding.tools}
                    endpoint = replace(endpoint, schemas=schemas | endpoint.schemas)
                targets = match(state, endpoint, listed)
        except Exception as exc:
            if state.epoch == epoch:
                if (state.endpoint is not None and state.targets and not state.list_failed
                        and transient_transport_error(exc)):
                    state.list_failed = state.retry = True
                    state.log("retained", _reason(exc), timing=timing)
                else:
                    self.offline(state, exc, timing)
            return
        if state.epoch == epoch and self.services.get(binding.name) is state:
            state.log("discovered", timing=timing, level=logging.DEBUG)
            previous = state.targets
            changed = state.endpoint != endpoint or state.list_failed
            state.list_failed = False
            state.failure = None
            state.failures = state.skip_retries = 0
            state.endpoint = endpoint
            state.candidates = []
            if state.static_endpoint is not None:
                for name in targets:
                    if name not in state.static_endpoint.schemas:
                        state.static_endpoint.schemas[name] = deepcopy(endpoint.schemas[name])
            if state.static_endpoint is not None or (state.verified and not self.resync):
                # Routine rediscovery keeps a live choice. A removed choice must not revive on rollback.
                for name, target in targets.items():
                    if name in previous and previous[name].matches(binding, endpoint):
                        target.generation = previous[name].generation
                state.targets = targets
                state.retry = state.static_endpoint is not None and targets.keys() != binding.tools
                if state.static_endpoint is not None:
                    state.verified = not state.retry
            else:
                state.targets = {name: target for name, target in state.targets.items()
                                 if name in targets and target.matches(binding, endpoint)}
            if (changed or previous.keys() != state.targets.keys()
                    or any(previous[name].model_allowed != target.model_allowed
                           for name, target in state.targets.items())):
                self.audit_service(state, "ready")

    async def recover(self, interval):
        while True:
            await asyncio.sleep(interval)
            if self.retry_policy and self.policy_task.done():
                await self.policy_changed("retry")
            self.recover_services()

    def recover_services(self):
        for state in self.services.values():
            if state.endpoint is not None:
                if state.list_failed and state.pending is not None and not state.pending.done():
                    continue
                if state.retry or getattr(state.watch, "out_of_sync", False):
                    if state.static_endpoint is not None:
                        self.refresh(state)
                    else:
                        self.recheck(state, notified=state.list_failed)
            elif state.retry:
                if state.skip_retries:
                    state.skip_retries -= 1
                else:
                    self.refresh(state)

    def snapshot(self, run_id):
        return RunTools(self, run_id)

    async def for_run(self, run_id):
        # A rollback to the SDK listener's previous digest may not emit an event.
        if self.applied_revision:
            await self.verify_policy()
        # Static contracts are pinned at discovery and checked live by MCPTransport.call.
        # Partial listings and changed contracts still need discovery before the next run.
        await asyncio.gather(*(asyncio.shield(self.refresh(state))
                               for state in self.services.values() if state.endpoint is not None
                               and (state.static_endpoint is None or not state.verified or state.retry)))
        return self.snapshot(run_id)

    async def close(self):
        self.closed = True
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.unsubscribe(self.policy_watch)
        await asyncio.gather(*self.retiring, *(self.unsubscribe(state.watch) for state in self.services.values()))


@asynccontextmanager
async def open_catalog(settings=None, *, registry=None, transport=None, recovery_interval=30,
                       registry_timeout=None, discovery_timeout=None, call_timeout=20, local_tools=(),
                       static_bindings=None, allow_tool=None, validate_policy=None):
    if registry_timeout is None:
        registry_timeout = timeout_seconds("NACOS_QUERY_TIMEOUT_SECONDS", 5)
    if discovery_timeout is None:
        discovery_timeout = timeout_seconds("MCP_DISCOVERY_TIMEOUT_SECONDS", 15)
    if registry is None:
        registry = NacosRegistry(settings)
    async with registry as client:
        catalog = Catalog(client, transport or MCPTransport(), discovery_timeout, call_timeout, registry_timeout)
        catalog.allow_tool = allow_tool
        catalog.validate_policy = validate_policy
        catalog.local_tools = {}
        for function in local_tools:
            if function.__name__ in catalog.local_tools:
                raise ValueError(f"Duplicate local tool: {function.__name__}")
            catalog.local_tools[function.__name__] = function

        try:
            catalog.static_names = frozenset(static_bindings or ())
            catalog.starting = True
            for position, (name, (binding, endpoint)) in enumerate((static_bindings or {}).items(), 1):
                catalog.checked_binding(binding, position)
                state = catalog.services[name] = Service(binding, static_endpoint=replace(endpoint, schemas={}))
                catalog.refresh(state)
            if client.configured:
                await catalog.policy_changed("startup")
                await catalog.wait_for_check(catalog.policy_task)
            catalog.starting = False
            if client.configured or static_bindings:
                initial = [state.pending for state in catalog.services.values()]
                if initial:
                    # A slow endpoint may finish in the background without delaying local tools.
                    await asyncio.wait(initial, timeout=min(registry_timeout, discovery_timeout))
                catalog.spawn(catalog.recover(recovery_interval))
            yield catalog
        finally:
            try:
                await catalog.close()
            finally:
                if transport is None:
                    await catalog.transport.aclose()
