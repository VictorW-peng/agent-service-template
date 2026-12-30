"""Offline contract checks for deployment approvals."""
import json
from pathlib import Path

import pytest

from app.framework.config.startup import Blocked
from app.framework.db.target import read_target


@pytest.fixture
def approval(tmp_path, monkeypatch):
    path = tmp_path / "approval.json"
    monkeypatch.setenv("DATABASE_TARGET_FILE", str(path))
    monkeypatch.setenv("PROJECT_ID", "quality-hub")
    monkeypatch.setenv("APP_ENV", "local")
    return path


def test_reserved_peer_is_separate_from_agent_domains(approval):
    source = Path("app/framework/db/protocol_v2/agent-reserved.example.json")
    approval.write_bytes(source.read_bytes())
    domains = ["agentscope", "agent_app"]
    target = read_target(domains)
    assert target["approved_empty_schemas"] == ["app"]
    for invalid in [["app", "app"], ["agent_app"], ["light_app"], ["pg_catalog"], ["project_meta"],
                    ["java_business_history"], ["bad name"], [False], None, "app"]:
        approval.write_text(json.dumps(dict(target, approved_empty_schemas=invalid)))
        with pytest.raises(Blocked):
            read_target(domains)
