"""Check the service identity and readiness without loading the business application."""
import argparse
import json
import os
from collections import ChainMap
from http.client import HTTPConnection, HTTPException


class CheckError(ValueError):
    """A deployment diagnostic that contains no configuration values."""


def check_identity(expected_name, expected_version):
    from .settings import PROJECT

    for field, expected in (("name", expected_name), ("version", expected_version)):
        if expected is not None and PROJECT[field] != expected:
            raise CheckError(f"application.json {field} mismatch")


def _listener(host, port, prefix):
    from . import settings
    from .environment import (INPUTS, read_environment_file, resolve_api_prefix,
                              resolve_server_listener, resolve_values)

    name = settings.selected_environment()
    overrides = {"SERVER_HOST": host, "SERVER_PORT": port, "AGENT_API_PREFIX": prefix}
    process = ChainMap({key: value for key, value in overrides.items() if value is not None}, os.environ)
    # A recorded URL is authoritative even if the launch file has disappeared.
    if overrides.keys() <= process.keys():
        values = process
    else:
        stored = read_environment_file(settings.ROOT, name, process)
        fields = {key: INPUTS[key] for key in overrides}
        values = resolve_values(name, fields, process, stored)
    return name, *resolve_server_listener(values), resolve_api_prefix(values)


def check_health(host, port, expected_name, expected_version, *, prefix=None):
    from .settings import PROJECT

    check_identity(expected_name, expected_version)
    name, host, port, prefix = _listener(host, port, prefix)
    target = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    connection = HTTPConnection(target, port, timeout=3)
    try:
        connection.request("GET", prefix + "/health")
        response = connection.getresponse()
        if response.status != 200:
            raise CheckError(f"health returned HTTP {response.status}")
        try:
            body = json.loads(response.read(65536))
        except (ValueError, RecursionError):
            raise CheckError("invalid health JSON") from None
    except (HTTPException, OSError):
        raise CheckError("health request failed, check listener and API prefix") from None
    finally:
        connection.close()
    if not isinstance(body, dict):
        raise CheckError("invalid health response")
    for key, expected in (("status", "ok"), ("app", PROJECT["name"]), ("version", PROJECT["version"])):
        if body.get(key) != expected:
            raise CheckError(f"health {key} mismatch")
    if not isinstance(body.get("model_configured"), bool):
        raise CheckError("health requires a boolean model_configured")
    if name == "production" and not body["model_configured"]:
        raise CheckError("health requires model_configured=true")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host")
    parser.add_argument("--port")
    parser.add_argument("--expected-name")
    parser.add_argument("--expected-version")
    args = parser.parse_args()
    try:
        check_health(args.host, args.port, args.expected_name, args.expected_version)
    except CheckError as error:
        parser.error(str(error))
    except Exception:
        parser.error("cannot load application manifest or listener configuration")
