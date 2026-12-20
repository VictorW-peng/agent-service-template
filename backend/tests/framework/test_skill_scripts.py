"""Real SDK calls to reviewed local Python packages with a scripted model."""
import json
from dataclasses import FrozenInstanceError, replace

import pytest

from app.bootstrap import application
from app.extensions import RunHooks, ToolResultRule
from support.runs import model_stream, replay, with_model
from .test_context_readback import invoke
from .test_context_window import ask
from .test_local_skills import batch, enable, names, package


def test_script_declarations_and_receipts_are_frozen():
    from app.extensions import RunResult, ScriptReceipt, SkillScripts

    receipt = ScriptReceipt(invocation_id="i", skill="one", script="run.py", status="success",
                            model_complete=True, output_status="hidden")
    receipts = [receipt]
    result = RunResult(answer="ok", script_receipts=receipts)
    receipts.clear()
    assert RunResult().script_receipts == ()
    assert result.script_receipts == (receipt,)
    with pytest.raises(FrozenInstanceError):
        receipt.status = "error"
    key = SkillScripts(name="one")
    with pytest.raises(ValueError, match="selector"):
        with with_model(None, business=replace(application, tool_results={key: ToolResultRule()})):
            pytest.fail("Accepted missing selector")
