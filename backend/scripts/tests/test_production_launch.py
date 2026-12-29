"""The deployment channel is private, single-use and bound to a live child."""

import pytest

from deploy.source import launch


def scope():
    return {"service": "agent", "environment": "production", "project": "sample", "version": "1.0.0",
            "name": "sample-agent", "template": "1.0.0", "database": "in-service", "instance": "cluster",
            "database_id": "22222222-3333-4444-8888-555555555555", "heads": {"agent_app": "reviewed"}}


@pytest.mark.parametrize("key", [*scope(), "challenge", "phase"])
def test_refuse_unrelated_receipt(key):
    data = dict(phase="db-migrate", challenge="current", scope=scope())
    if key in data:
        data[key] = "old"
    else:
        data["scope"][key] = "other"
    with pytest.raises(ValueError):
        launch.match(data, "db-migrate", "current", scope())


def test_claim_then_revalidate():
    first = dict(scope(), database_id=None)
    receipt = dict(phase="db-migrate", challenge="current", scope=scope())
    assert launch.match(receipt, "db-migrate", "current", first) == scope()
    receipt["scope"]["database_id"] = None
    with pytest.raises(ValueError):
        launch.match(receipt, "db-migrate", "current", first)
