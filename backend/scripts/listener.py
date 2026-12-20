"""Resolve one launch with the same configuration and auth checks as app.serve."""
from app.framework.config.settings import api_prefix, auth_mode, server_listener


if __name__ == "__main__":
    auth_mode()
    host, port = server_listener()
    target = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    if ":" in target:
        target = f"[{target}]"
    print(host, port, f"http://{target}:{port}{api_prefix()}/health", sep="\n")
