"""PostgreSQL engine configuration for migrations and application queries."""

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


def parse_database_url(url):
    parsed = make_url(url)
    if parsed.drivername != "postgresql+asyncpg":
        raise ValueError("POSTGRESQL_DATABASE_URL requires postgresql+asyncpg")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("POSTGRESQL_DATABASE_URL port must be between 1 and 65535")
    tls = parsed.query.get("ssl", parsed.query.get("sslmode", "prefer"))
    if tls not in ("disable", "allow", "prefer", "require", "verify-ca", "verify-full"):
        raise ValueError("Invalid PostgreSQL SSL mode")
    parsed = parsed.difference_update_query(["ssl", "sslmode"])
    return parsed, tls


def create_engine(url):
    parsed, tls = parse_database_url(url)
    return create_async_engine(
        parsed,
        hide_parameters=True,
        connect_args={
            "ssl": tls,
            "server_settings": {"search_path": "agentscope", "timezone": "Asia/Shanghai"},
        },
    )
