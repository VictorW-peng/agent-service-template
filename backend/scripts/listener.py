"""Resolve one launch with the same configuration and auth checks as app.serve."""
import argparse
from decimal import Decimal
import os
import socket
from urllib.parse import urlsplit

from app.framework.config.environment import resolve_integration_settings, resolve_shutdown_timeout
from app.framework.config.health import CheckError, check_health
from app.framework.config.settings import api_prefix, auth_mode, run_token_limit, server_listener


def _format_shutdown_seconds(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return format(Decimal(str(value)), "f").rstrip("0").rstrip(".")


def check_bind(host, port):
    # A hostname can resolve to multiple addresses. asyncio binds each of them.
    try:
        for family, _, _, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            with socket.create_server(address, family=family):
                pass
    except OSError as error:
        raise SystemExit(f"Cannot bind {host}:{port}: {error}") from error


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-bind", nargs=2, metavar=("HOST", "PORT"))
    parser.add_argument("--check-health", metavar="URL")
    parser.add_argument("--show-model-requests", action="store_true")
    args = parser.parse_args()
    if args.check_health:
        # Status must probe the recorded endpoint even when the current configuration changed.
        url = urlsplit(args.check_health)
        os.environ["AGENT_API_PREFIX"] = url.path.removesuffix("/health")
        try:
            check_health(url.hostname, str(url.port), None, None)
        except CheckError:
            raise SystemExit(1)
        raise SystemExit(0)
    if args.check_bind:
        check_bind(args.check_bind[0], int(args.check_bind[1]))
        raise SystemExit(0)
    auth_mode(debug_model_requests=args.show_model_requests)
    try:
        run_token_limit(os.getenv("AGENT_RUN_TOKEN_LIMIT"))
        if os.getenv("AGENT_KNOWLEDGE_CONFIG"):
            from app.framework.knowledge.config import load_config
            load_config()
        resolve_integration_settings(os.environ)
        shutdown_seconds = resolve_shutdown_timeout(os.environ)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    host, port = server_listener()
    target = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    if ":" in target:
        target = f"[{target}]"
    print(host, port, f"http://{target}:{port}{api_prefix()}/health", _format_shutdown_seconds(shutdown_seconds), sep="\n")
