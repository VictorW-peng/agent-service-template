from contextlib import nullcontext
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from app.extensions import ReadOnly, tool_policy
from app.framework.agentscope.tools import RunToolkit
from app.framework.tools.catalog import open_catalog


class LocalToolsTests(IsolatedAsyncioTestCase):
    def test_versions_are_frozen_and_do_not_grant_new_tools(self):
        from dataclasses import replace
        from app.bootstrap import application

        @tool_policy(ReadOnly())
        def lookup():
            return "ok"

        versions = {lookup: "v2"}
        business = replace(application, local_tools=(lookup,), local_tool_versions=versions)
        versions.clear()
        self.assertEqual(business.local_tool_versions[lookup], "v2")
        with self.assertRaises(TypeError):
            business.local_tool_versions[lookup] = "other"
        with self.assertRaises(ValueError):
            replace(application, local_tool_versions={lookup: "v3"})
        for value in ("", "\n", "1\n2", "x" * 256, 5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                replace(business, local_tool_versions={lookup: value})

    async def test_default_model_tool_list_is_empty(self):
        async with open_catalog(registry=nullcontext(SimpleNamespace(configured=False))) as catalog:
            run = await catalog.for_run("run")
            self.assertEqual(await RunToolkit(run).get_tool_schemas(), [])

    async def test_run_exposes_registered_function_for_model_adapter(self):
        @tool_policy(ReadOnly())
        def lookup():
            """Read a marker."""
            return "ok"

        async with open_catalog(registry=nullcontext(SimpleNamespace(configured=False)),
                                local_tools=(lookup,)) as catalog:
            run = await catalog.for_run("run")
            self.assertIs(run.local_tools["lookup"], lookup)
