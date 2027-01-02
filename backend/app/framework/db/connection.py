"""PostgreSQL engine configuration for migrations and application queries."""

import os
import re
import ssl

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine


from ..config.paths import ROOT
from ..config.startup import Blocked
from ..config.startup_contract import SSL_MODES


def tls_options(mode, certificate):
    if mode not in SSL_MODES:
        raise Blocked("DATABASE_SSL_MODE")
    if mode not in ("verify-ca", "verify-full"):
        return mode
    if not certificate:
        raise Blocked("DATABASE_SSL_ROOT_CERT")
    try:
        context = ssl.create_default_context(cafile=ROOT / certificate)
        context.check_hostname = mode == "verify-full"
        return context
    except (OSError, ValueError):
        raise Blocked("DATABASE_SSL_ROOT_CERT") from None


def database_url(env=os.environ):
    for key in ("DATABASE_HOST", "DATABASE_PORT", "DATABASE_NAME", "DATABASE_USERNAME", "DATABASE_PASSWORD"):
        value = env.get(key, "")
        if not value.strip() or any(c in value for c in "\r\n\0") or value.startswith("REPLACE_WITH_"):
            raise Blocked(key)
    host = env["DATABASE_HOST"]
    if re.search(r"[\s/,@?#]", host):
        raise Blocked("DATABASE_HOST")
    port = env["DATABASE_PORT"]
    if not re.fullmatch("[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise Blocked("DATABASE_PORT")
    mode = env.get("DATABASE_SSL_MODE")
    tls_options(mode, env.get("DATABASE_SSL_ROOT_CERT"))
    return URL.create("postgresql+asyncpg", env["DATABASE_USERNAME"], env["DATABASE_PASSWORD"],
                      host, int(port), env["DATABASE_NAME"], query={"ssl": mode})


def parse_database_url(url):
    parsed = make_url(url)
    if parsed.drivername != "postgresql+asyncpg":
        raise ValueError("Database connection requires postgresql+asyncpg")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("DATABASE_PORT must be between 1 and 65535")
    tls = parsed.query.get("ssl", parsed.query.get("sslmode", "prefer"))
    if tls not in SSL_MODES:
        raise ValueError("Invalid PostgreSQL SSL mode")
    parsed = parsed.difference_update_query(["ssl", "sslmode"])
    return parsed, tls


def create_engine(url):
    parsed, tls = parse_database_url(url)
    return create_async_engine(
        parsed,
        hide_parameters=True,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args={
            "ssl": tls_options(tls, os.getenv("DATABASE_SSL_ROOT_CERT")),
            "server_settings": {"search_path": "agentscope", "timezone": "Asia/Shanghai"},
        },
    )
