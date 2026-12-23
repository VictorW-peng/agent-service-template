import asyncio
import json
import os
from collections import Counter, defaultdict
from contextlib import contextmanager

from .audit import Invocation, publish_summary
from .mcp_transport import ContractChanged, DiscoveryTiming, ToolCallError, record_receipt, transport_timeout
from .policy import authorized, model_targets, valid_arguments


WRITE_ERROR_MESSAGES = {
    "completed": "业务系统已完成写入，但未能返回完整结果。请勿重复提交。",
    "not_sent": "业务系统已确认本次写入未发出。",
    "rejected": "业务系统已拒绝本次写入。",
}


@contextmanager
def pause_transport_timeout(timer):
    """Charge permission checks to their own budget, without renewing transport time."""
    clock = asyncio.get_running_loop().time
    remaining = timer.when() - clock()
    if remaining <= 0:
        raise TimeoutError
    timer.reschedule(None)
    try:
        yield
    finally:
        timer.reschedule(clock() + remaining)


def remote_source(target):
    binding = target.binding
    return ("static" if binding.version is None else "nacos",
            binding.name, binding.version or "-", target.definition.name)


class RunTools:
    def __init__(self, catalog, run_id):
        self.catalog = catalog
        self.run_id = run_id
        self.script_name = None
        self.knowledge_name = None
        self.execute_remote = None
        self.audit_factory = None
        self.mcp_result_meta_aliases = {}
        self._in_use = Counter()
        self._active_calls = {}
        self.tracks_model_events = False
        self.targets = {}
        self.unavailable = list(catalog.unavailable())
        self.origins = defaultdict(list)
        for service, state in catalog.services.items():
            binding = state.binding
            endpoint = state.endpoint
            known_names = set(binding.tools or ()) | set(binding.model_tools or ())
            if endpoint is not None:
                known_names.update(endpoint.schemas)
            for name in known_names:
                self.origins[name].append(binding)
        models = defaultdict(list)
        for service, state in catalog.services.items():
            if state.endpoint is None:
                continue
            for name, target in state.targets.items():
                if catalog.allow_tool is None or catalog.allow_tool(target.binding, name):
                    self.targets[service, name] = target
                if target.model_allowed:
                    models[name].append(target)
        self.local_tools = catalog.local_tools
        # Policy restrictions must not resolve a name conflict in favour of a different service.
        unique = model_targets(models, self.local_tools, self.unavailable)
        self.model_targets = {name: target for name, target in unique.items()
                              if (target.binding.name, name) in self.targets}
        self.remote_model_names = frozenset(self.model_targets)

        self.missing = {}
        for service, state in catalog.services.items():
            binding = state.binding
            allowed = binding.model_tools if binding.model_tools is not None else binding.tools
            if allowed is None and state.endpoint is not None:
                allowed = state.endpoint.schemas.keys()
            if allowed is None:
                self.missing[service] = (binding, frozenset())
            else:
                missing = {name for name in allowed if (service, name) not in self.targets
                           or self.targets[service, name] is not self.model_targets.get(name)}
                if missing:
                    self.missing[service] = (binding, missing)

    def credential_values(self):
        # Keep the headers used by this run even if the catalog has since refreshed.
        for target in self.targets.values():
            yield from target.endpoint.headers.values()
        for state in self.catalog.services.values():
            for ref in state.binding.headers_from_env.values():
                if value := os.getenv(ref):
                    yield value

    def model_available(self, name):
        return (name == self.knowledge_name or name in self.local_tools
                or authorized(self.catalog, self.model_targets[name], "model"))

    def unavailable_capabilities(self, unavailable, selected):
        # Report only public descriptions still approved under the current binding.
        missing = dict(self.missing)
        for name in unavailable:
            binding = self.model_targets[name].binding
            missing[binding.name] = (binding, {name})
        descriptions = set()
        for service, (binding, names) in missing.items():
            state = self.catalog.services.get(service)
            if state is None or state.binding != binding:
                continue
            if selected is not None and (not names or names.isdisjoint(selected)):
                continue
            label = binding.description.strip()
            descriptions.add(label if label and label != service else "部分业务功能")
        return sorted(descriptions)

    def active_model_call(self, reply, call):
        return self._active_calls.get((reply, call))

    def invocation(self, name, initiator, source, service="-", version="-", *, function=None):
        call = Invocation(self.run_id, name, initiator, source, service, version)
        if self.audit_factory is not None:
            call.audit = self.audit_factory(call, function)
        return call

    def business_invocation(self, fn, *, direct=False):
        name = getattr(fn, "__name__", None)
        known = (hasattr(fn, "__direct_tool__") if direct else
                 name and self.local_tools.get(name) is fn and not hasattr(fn, "__direct_tool__"))
        return self.invocation(name, "business", "local" if known else "unknown", function=fn if known else None)

    @property
    def pending_model_calls(self):
        return tuple(self._active_calls.values())

    async def finish_model_calls(self):
        for invocation in self.pending_model_calls:
            await invocation.finish(reason="cancelled")
        self._active_calls.clear()

    async def model_event(self, reply, call, name, state):
        self.tracks_model_events = True
        key = reply, call
        invocation = self._active_calls.get(key)
        if invocation is None:
            invocation = self.model_invocation(name)
            self._active_calls[key] = invocation
        if state is not None:
            del self._active_calls[key]
            if invocation.source not in ("local", "knowledge") and invocation.name not in self.remote_model_names:
                await invocation.finish("denied")
            else:
                await invocation.finish("denied" if state == "denied" else None)
        return invocation

    def model_invocation(self, name):
        if name == self.knowledge_name:
            return self.invocation(name, "model", "knowledge")
        if name in self.local_tools or (self.script_name and name == self.script_name):
            return self.invocation(name, "model", "local", function=self.local_tools.get(name))
        candidates = self.origins.get(name, ())
        model_tool = self.model_targets.get(name)
        if model_tool:
            binding = model_tool.binding
        else:
            binding = candidates[0] if len(candidates) == 1 else None
        return self.invocation(name, "model", "mcp" if candidates else "unknown",
                               binding.name if binding else "-", binding.version if binding and binding.version else "-")

    async def call(self, service, name, arguments, *, summarize=None, emit=None):
        result, invocation = await self._call(service, name, arguments, "business")
        await publish_summary(invocation, result, summarize, emit)
        return result

    async def call_model(self, name, arguments, invocation=None):
        target = self.model_targets[name]
        result, _ = await self._call(target.binding.name, name, arguments, "model", invocation)
        return result

    async def _call(self, service, name, arguments, initiator, invocation=None, *, receipt_state=None):
        target = self.targets.get((service, name))
        state = self.catalog.services.get(service)
        binding = target.binding if target else self.catalog.binding_for(service)
        version = binding.version if binding and binding.version else "-"
        if invocation is None:
            known = binding is not None and binding in self.origins.get(name, ())
            invocation = self.invocation(name, initiator, "mcp" if known else "unknown",
                                         binding.name if binding else "-", version)
        status = "denied"
        key = service, name, initiator
        tracked = False

        def available():
            return (target is not None and authorized(self.catalog, target, initiator)
                    and self.targets.get((service, name)) is target
                    and (initiator != "model" or self.model_targets.get(name) is target))

        def binding_valid(_source):
            # Recheck the original target, including its contract, even during transport.
            return not self._in_use[key] or available()

        def check_access():
            nonlocal status
            if not available():
                status = "denied"
                if not invocation.dispatched:
                    invocation.record(status)
                raise ToolCallError(f"{service}/{name} 无法核实结果：工具不可用。", kind="denied")

        async def check_registration():
            if state.static_endpoint is None:
                await self.catalog.verify_policy()
                check_access()
                if not await self.catalog.wait_for_check(self.catalog.recheck(state)):
                    state.log("retained", "registration_timeout")
                check_access()

        async def transport(send, evidence):
            nonlocal status, tracked

            def received(result):
                alias = self.mcp_result_meta_aliases.get((service, name), "result_meta")
                record_receipt(invocation, result, alias)
                evidence(result)

            async def before_send():
                nonlocal status, tracked
                check_access()
                with pause_transport_timeout(limit):
                    status = "access_unavailable"
                    meta = await send()
                self._in_use[key] += 1
                tracked = True
                status = "unknown"
                return meta

            epoch = state.epoch
            timing = DiscoveryTiming("tool_call")
            try:
                async with asyncio.timeout(self.catalog.call_timeout) as limit:
                    result = await self.catalog.transport.call(target.endpoint, name, arguments,
                                                               before_send=before_send, received=received)
            except ContractChanged:
                invocation.record("not_sent", reason="contract_changed")
                self.catalog.contract_changed(target)
                raise
            except ToolCallError:
                if status == "unknown":
                    status = "failed"
                raise
            except Exception as exc:
                if status in ("access_unavailable", "denied"):
                    raise
                if self.catalog.services.get(service) is state and state.epoch == epoch:
                    self.catalog.offline(state, exc, timing)
                timeout = transport_timeout(exc)
                invocation.record(invocation.interrupted_status, reason="timeout" if timeout else "transport_error")
                reason = "工具调用超时" if timeout else "工具调用失败"
                raise ToolCallError(f"{service}/{name} 无法核实结果：{reason}。",
                                    kind="timeout" if timeout else "error") from None
            if result.is_error:
                if target.endpoint.receipt_tool and invocation.upstream_state in WRITE_ERROR_MESSAGES:
                    raise ToolCallError(WRITE_ERROR_MESSAGES[invocation.upstream_state])
                raise ToolCallError(f"{service}/{name} 无法核实结果：工具执行失败。", kind="error")
            return result

        async def dispatch(send, evidence):
            nonlocal tracked
            try:
                return await transport(send, evidence)
            except BaseException:
                # An offline endpoint cannot remain in use while looking up a receipt.
                if tracked:
                    self._in_use[key] -= 1
                    tracked = False
                raise

        try:
            check_access()
            status = "invalid_arguments"
            if not valid_arguments(target, arguments):
                raise ToolCallError(f"{service}/{name} 无法核实结果：参数无效。", kind="invalid_arguments")
            arguments = json.loads(json.dumps(arguments, allow_nan=False))
            if self.execute_remote is None or invocation.audit is None:
                status = "access_unavailable"
                raise ToolCallError("无法核验工具调用。", kind="denied")
            status = "failed"
            result = await self.execute_remote(invocation, target, arguments, check_access, binding_valid,
                                               dispatch, receipt_state, check_registration)
            check_access()
            status = "success"
            return result, invocation
        except asyncio.CancelledError:
            status = invocation.interrupted_status
            invocation.record(status, reason="cancelled")
            raise
        finally:
            # A transport failure may take the endpoint offline. Keep the binding
            # only for other in-flight calls and results still used by this run.
            if tracked and (status != "success" or receipt_state is not None):
                self._in_use[key] -= 1
            await invocation.finish(status, receipt=result if status == "success" else None)
