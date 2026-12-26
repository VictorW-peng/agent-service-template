"""Fast CLI tests for scripts/mcp_contract_snapshot.py."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = BACKEND_ROOT / "scripts" / "mcp_contract_snapshot.py"


def _load_snapshot_module():
    spec = importlib.util.spec_from_file_location("mcp_contract_snapshot_cli", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _invoke_in_process(module, *args: str) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = module.main(list(args))
    return code, out.getvalue(), err.getvalue()


def _write_app_module(directory: Path, module_name: str, body: str) -> None:
    (directory / f"{module_name}.py").write_text(textwrap.dedent(body), encoding="utf-8")


_APP_V1 = """
from datetime import UTC, datetime
from typing import Literal

from agentscope.app.storage import AgentData
from pydantic import BaseModel, ConfigDict

from app.extensions import (
    AccessPolicy,
    Branding,
    BusinessApp,
    ReadOnly,
    ResultMeta,
    ResultSource,
    build_result_meta,
    tool_policy,
)


class AlarmRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm_id: str
    severity: Literal["high", "low"]


class AlarmResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[AlarmRow]
    result_meta: ResultMeta


@tool_policy(ReadOnly())
async def list_alarms(site: str, limit: int = 10) -> AlarmResponse:
    \"\"\"List equipment alarms by site.\"\"\"
    return AlarmResponse(
        items=[AlarmRow(alarm_id="A-1", severity="high")],
        result_meta=build_result_meta(
            sources=[ResultSource(code="mes", name="MES")],
            data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
        ),
    )


async def _resolve(_req):
    return None


async def _decide(_login, _target):
    return None


application = BusinessApp(
    AgentData(name="snapshot-demo"),
    branding=Branding(name="snapshot-demo", welcome="hi"),
    access=AccessPolicy(resolve=_resolve, decide=_decide),
    exposed_mcp_tools=(list_alarms,),
)
"""

_APP_ADDED_TOOL = _APP_V1 + """

@tool_policy(ReadOnly())
async def get_health_metric(unit_id: str) -> AlarmResponse:
    \"\"\"Fetch one unit health metric.\"\"\"
    return AlarmResponse(
        items=[],
        result_meta=build_result_meta(
            sources=[ResultSource(code="mes", name="MES")],
            data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
        ),
    )


application = BusinessApp(
    AgentData(name="snapshot-demo"),
    branding=Branding(name="snapshot-demo", welcome="hi"),
    access=AccessPolicy(resolve=_resolve, decide=_decide),
    exposed_mcp_tools=(list_alarms, get_health_metric),
)
"""

_APP_REMOVED_TOOL = _APP_V1 + """
application = BusinessApp(
    AgentData(name="snapshot-demo"),
    branding=Branding(name="snapshot-demo", welcome="hi"),
    access=AccessPolicy(resolve=_resolve, decide=_decide),
    exposed_mcp_tools=(),
)
"""

_APP_CHANGED_INPUT = _APP_V1.replace(
    "async def list_alarms(site: str, limit: int = 10) -> AlarmResponse:",
    "async def list_alarms(site: str, limit: int = 10, include_cleared: bool = False) -> AlarmResponse:",
)

_APP_CHANGED_OUTPUT = _APP_V1.replace(
    'severity: Literal["high", "low"]',
    'severity: Literal["critical", "high", "low"]',
)


class MCPContractSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = _load_snapshot_module()

    def test_write_and_verify_snapshot_is_deterministic_and_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_app_module(tmp_path, "snap_demo_app", _APP_V1)
            snapshot = tmp_path / "snapshots" / "mcp-contract.json"
            sys.path.insert(0, str(tmp_path))
            try:
                code, out, err = _invoke_in_process(
                    self.cli, "--app", "snap_demo_app:application", "--snapshot", str(snapshot)
                )
                self.assertNotEqual(code, 0)
                self.assertIn("not found", (out + err).lower())

                code, _out, err = _invoke_in_process(
                    self.cli, "--app", "snap_demo_app:application", "--snapshot", str(snapshot), "--write"
                )
                self.assertEqual(code, 0, err)
                self.assertTrue(snapshot.is_file())
                data = json.loads(snapshot.read_text(encoding="utf-8"))
                self.assertEqual([t["name"] for t in data["tools"]], ["list_alarms"])
                tool = data["tools"][0]
                self.assertEqual(
                    set(tool.keys()), {"name", "description", "inputSchema", "outputSchema", "annotations"}
                )
                self.assertEqual(tool["inputSchema"].get("additionalProperties"), False)
                self.assertTrue(tool["annotations"].get("readOnlyHint"))

                code, _out, err = _invoke_in_process(
                    self.cli, "--app", "snap_demo_app:application", "--snapshot", str(snapshot)
                )
                self.assertEqual(code, 0, err)
            finally:
                sys.path.remove(str(tmp_path))
                sys.modules.pop("snap_demo_app", None)

    def test_detects_added_removed_input_and_output_schema_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            modules = {
                "snap_v1": _APP_V1,
                "snap_added": _APP_ADDED_TOOL,
                "snap_removed": _APP_REMOVED_TOOL,
                "snap_input": _APP_CHANGED_INPUT,
                "snap_output": _APP_CHANGED_OUTPUT,
            }
            for mod_name, body in modules.items():
                _write_app_module(tmp_path, mod_name, body)
            snapshot = tmp_path / "contract.json"
            sys.path.insert(0, str(tmp_path))
            try:
                code, _out, err = _invoke_in_process(
                    self.cli, "--app", "snap_v1:application", "--snapshot", str(snapshot), "--write"
                )
                self.assertEqual(code, 0, err)

                cases = (
                    ("added_tool", "snap_added:application", "get_health_metric"),
                    ("removed_tool", "snap_removed:application", "list_alarms"),
                    ("changed_input", "snap_input:application", "include_cleared"),
                    ("changed_output", "snap_output:application", "critical"),
                )
                for label, target, expected_token in cases:
                    with self.subTest(case=label):
                        code, out, err = _invoke_in_process(
                            self.cli, "--app", target, "--snapshot", str(snapshot)
                        )
                        self.assertNotEqual(code, 0)
                        self.assertIn(expected_token, out + err)
            finally:
                sys.path.remove(str(tmp_path))
                for mod_name in modules:
                    sys.modules.pop(mod_name, None)

    def test_standalone_subprocess_cli_against_default_business_application(self):
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "default-contract.json"
            env = dict(os.environ)
            written = subprocess.run(
                [sys.executable, "-X", "utf8", str(SCRIPT_PATH), "--snapshot", str(snapshot), "--write"],
                cwd=str(BACKEND_ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(written.returncode, 0, written.stderr)
            self.assertEqual(json.loads(snapshot.read_text(encoding="utf-8")), {"tools": []})
            code, _out, err = _invoke_in_process(self.cli, "--snapshot", str(snapshot))
            self.assertEqual(code, 0, err)

    def test_snapshot_allows_tool_max_output_bytes_above_default_65536(self):
        app_large_output = _APP_V1.replace(
            "    Branding,\n",
            "    Branding,\n    ExposedMCPTool,\n",
        ).replace(
            "exposed_mcp_tools=(list_alarms,),",
            "exposed_mcp_tools=(ExposedMCPTool(list_alarms, max_output_bytes=131072),),",
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_app_module(tmp_path, "snap_large_output", app_large_output)
            snapshot = tmp_path / "large-output.json"
            sys.path.insert(0, str(tmp_path))
            try:
                code, _out, err = _invoke_in_process(
                    self.cli,
                    "--app",
                    "snap_large_output:application",
                    "--snapshot",
                    str(snapshot),
                    "--write",
                )
                self.assertEqual(code, 0, err)
                code, _out, err = _invoke_in_process(
                    self.cli,
                    "--app",
                    "snap_large_output:application",
                    "--snapshot",
                    str(snapshot),
                )
                self.assertEqual(code, 0, err)
            finally:
                sys.path.remove(str(tmp_path))
                sys.modules.pop("snap_large_output", None)
