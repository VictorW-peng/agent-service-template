"""Regression tests for provenance across SDK history, summaries and readback."""
import json
from dataclasses import replace

import pytest
from pydantic import BaseModel, ConfigDict

from app.bootstrap import application
from app.extensions import ContextPolicy, Keep, OutputType, ReadOnly, ToolResultRule, tool_policy
from support.runs import find_first, find_response, model_stream, structured_call, wait_run, with_model
from .test_context_readback import directory_entries, invoke, tool_result
from .test_context_retention import Device, REPORT
from .test_context_window import SMALL, ask, is_summary, summary_response
from support.prompts import calibrate_small_prompt


@pytest.fixture(autouse=True)
def _calibrated_small_prompt(monkeypatch, tmp_path_factory):
    from .test_context_window import SMALL
    calibrate_small_prompt(monkeypatch, tmp_path_factory, SMALL)
