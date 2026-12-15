"""PostgreSQL engine configuration shared by migration and runtime roles."""

import os
from getpass import getuser

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


def create_engine(url):
    parsed = make_url(url)
    if parsed.drivername != "postgresql+asyncpg":
        raise ValueError("POSTGRESQL_DATABASE_URL requires postgresql+asyncpg")
    tls = parsed.query.get("ssl", parsed.query.get("sslmode", "prefer"))
    if tls not in ("disable", "allow", "prefer", "require", "verify-ca", "verify-full"):
        raise ValueError("Invalid PostgreSQL SSL mode")
    parsed = parsed.difference_update_query(["ssl", "sslmode"])
    return create_async_engine(
        parsed,
        hide_parameters=True,
        connect_args={
            "ssl": tls,
            "server_settings": {"search_path": "agentscope", "timezone": "Asia/Shanghai"},
        },
    )


def database_target(engine):
    # Use the dialect's effective endpoint, including host/port/database query overrides.
    _, options = engine.dialect.create_connect_args(engine.url)
    database = (
        options.get("database") or os.getenv("PGDATABASE")
        or options.get("user") or os.getenv("PGUSER") or getuser()
    )
    return (
        options.get("host") or os.getenv("PGHOST"),
        options.get("port") or int(os.getenv("PGPORT") or 5432),
        database,
        options.get("dsn"),
        options.get("service"),
        options.get("servicefile"),
    )
