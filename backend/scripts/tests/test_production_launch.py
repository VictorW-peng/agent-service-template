"""Production uses the same checked entry point on each systemd restart."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_no_supervised_entry_required():
    unit = (ROOT / "deploy/source/agent.service.in").read_text()
    assert "service.sh run production" in unit
    assert "Restart=on-failure" in unit
    assert "APP_ENV_FILE=" in unit and "EnvironmentFile=" not in unit
    for name in ("agent-auto.service.in", "launch.py", "auto.py", "handoff.py"):
        assert name not in (ROOT / "scripts/release.py").read_text()
        assert name not in unit
