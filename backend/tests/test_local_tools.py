from contextlib import nullcontext
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from app.tools.catalog import open_catalog


class LocalToolsTests(IsolatedAsyncioTestCase):
    async def test_default_model_tool_list_is_empty(self):
        async with open_catalog(registry=nullcontext(SimpleNamespace(configured=False))) as catalog:
            run = await catalog.for_run("run")
            self.assertEqual(await run.toolkit.get_tool_schemas(), [])
