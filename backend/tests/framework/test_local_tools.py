from contextlib import nullcontext
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from app.framework.agentscope.tools import RunToolkit
from app.framework.tools.catalog import open_catalog


class LocalToolsTests(IsolatedAsyncioTestCase):
    async def test_default_model_tool_list_is_empty(self):
        async with open_catalog(registry=nullcontext(SimpleNamespace(configured=False))) as catalog:
            run = await catalog.for_run("run")
            self.assertEqual(await RunToolkit(run).get_tool_schemas(), [])

    async def test_run_exposes_registered_function_for_model_adapter(self):
        def lookup():
            """Read a marker."""
            return "ok"

        async with open_catalog(registry=nullcontext(SimpleNamespace(configured=False)),
                                local_tools=(lookup,)) as catalog:
            run = await catalog.for_run("run")
            self.assertIs(run.local_tools["lookup"], lookup)
