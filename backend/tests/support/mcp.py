import asyncio
from contextlib import AsyncExitStack, nullcontext

from app.framework.tools.catalog import open_catalog
from app.framework.tools.nacos import Endpoint, RegistryError


SCHEMA = {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}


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
