import asyncio
from contextlib import AsyncExitStack, nullcontext
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.bootstrap import application
from app.extensions import RunHooks
from app.framework.agentscope.events import Attempt
from app.framework.agentscope.policies import compile_policies
from app.framework.agentscope.tool_access import bind_remote_access
from app.framework.runtime.access import Access
from app.framework.runtime.observation import RunObservation
from app.framework.runtime.operations import RunOperations
from app.framework.runtime.run_access import BoundAccess

from app.framework.tools.catalog import open_catalog
from app.framework.tools.declarations import PolicyRef
from app.framework.tools.nacos import Endpoint, RegistryError


SCHEMA = {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}


def query_policies(*names):
    return {name: PolicyRef(operation="query") for name in names}


async def audited_run(catalog, run_id, records=None):
    """Exercise the framework's real permission and audit adapters with an isolated store."""
    tools = await catalog.for_run(run_id)
    access = BoundAccess(Access.development("fixture"), "session", run_id, None)
    store = AsyncMock()
    if records is not None:
        store.finish_audit.side_effect = records.append
    observation = RunObservation(store, app_name="fixture", app_version="1", template_version="1",
                                 agent_id="fixture", session_id="session", run_id=run_id)
    attempt = Attempt(run_id, "input", AsyncMock(), observation=observation)
    attempt.policies = compile_policies(application)
    attempt.run = SimpleNamespace(original_run_id=run_id)
    attempt.operations = RunOperations(store, access, run_id, run_id, None, monotonic() + 60, 10, 5, 1,
                                       lambda: False, lambda: None, store.open_confirmation)
    attempt.access = access
    attempt.tools = tools
    attempt.hooks = RunHooks()
    bind_remote_access(attempt, application)
    return tools


class Registry:
    namespace = "plant"
    configured = True

    def __init__(self, data_id, policies, endpoints):
        self.data_id = data_id
        self.policies = policies
        self.endpoints = endpoints
        self.listeners = {}
        self.discovered = []

    def watch(self, key, callback):
        self.listeners[key] = callback
        handle = AsyncExitStack()
        handle.callback(self.listeners.pop, key)
        return handle

    async def watch_bindings(self, on_change):
        return self.watch(self.data_id, on_change)

    async def watch_service(self, key, on_change):
        return self.watch(key, on_change)

    async def read_bindings(self):
        policy = self.policies.get(self.data_id, {})
        if isinstance(policy, RegistryError):
            raise policy
        return policy.copy()

    async def resolve(self, binding):
        key = f"{binding.name}/{binding.version}"
        self.discovered.append(key)
        endpoints = self.endpoints.get(key)
        if not endpoints:
            raise RegistryError("missing version", retryable=True)
        if isinstance(endpoints, RegistryError):
            raise endpoints
        return endpoints


def endpoint(path, *names):
    return Endpoint(f"https://fixture.test/{path}", "streamable_http",
                    {"Authorization": "private-test-key"}, dict.fromkeys(names, SCHEMA))


async def wait_for_tools(catalog, *names):
    async with asyncio.timeout(2):
        while True:
            run = await catalog.for_run("observe")
            if run.remote_model_names == set(names):
                return run
            await asyncio.sleep(0)


def catalog_factory(registry, **options):
    def catalog():
        return open_catalog(registry=nullcontext(registry), **options)

    return catalog
