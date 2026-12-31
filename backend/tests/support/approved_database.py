"""Adapt an opt-in test URL to runtime fields. Never mint approval or migrate here."""
import json
import os
from pathlib import Path

from app.framework.db.connection import parse_database_url


def approved_database(url, prefix="STORE"):
    parsed, mode = parse_database_url(url)
    target = Path(os.environ[prefix + "_TEST_DATABASE_TARGET_FILE"]).resolve(strict=True)
    binding = json.loads(target.read_bytes())
    if (not binding.get("database_id") or binding["environment"] != "local"
            or not parsed.username or not parsed.password or not parsed.host or not parsed.database):
        raise ValueError("Use only an approved local test database")
    return dict(DATABASE_HOST=parsed.host, DATABASE_PORT=str(parsed.port or 5432), DATABASE_TYPE="postgresql",
                DATABASE_NAME=parsed.database, DATABASE_USERNAME=parsed.username, DATABASE_PASSWORD=parsed.password,
                DATABASE_SSL_MODE=mode, DATABASE_TARGET_FILE=str(target), PROJECT_ID=binding["project_id"],
                DATABASE_MIGRATION_MODE="validate")
