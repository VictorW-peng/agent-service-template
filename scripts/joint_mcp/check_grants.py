"""Check Agent proofs in the companion MCP SDK test application, without a network listener."""
import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from unittest.mock import patch


AUDIENCE = "joint-receiver"
TOOL = "inspect_value"
OPERATION = "joint-op"
RAW = {"nested": ["1", "2"]}


async def issue():
    from app.extensions import Owner
    from app.framework.agentscope.confirmation_signer import confirmation_grant, standard_signer
    from app.framework.tools.nacos import parse_bindings

    secret = secrets.token_urlsafe(36)
    os.environ["MCP_DELEGATION_SECRET"] = secret
    signer = standard_signer()
    owner = Owner(app_id="agent", kind="user", user_id="u1")
    service = {"version": "1", "tools": "*", "policies": {
        TOOL: {"operation": "write", "writeContract": "mcp-05", "audience": AUDIENCE,
               "receiptTool": "get_operation_receipt"},
    }}
    binding = parse_bindings(json.dumps({"sample": service}))["sample"]

    async def sign(arguments, **changes):
        grant = confirmation_grant(binding, TOOL, owner, OPERATION, arguments)
        return await signer.sign(replace(grant, **changes))

    with patch("time.time", return_value=time.time() - 600):
        expired = await sign(RAW)
    return dict(secret=secret, expired=expired, raw=await sign(RAW), empty=await sign({}),
                audience=await sign(RAW, audience="other"), tool=await sign(RAW, tool="other"),
                operation=await sign(RAW, operation_id="other"), issuer=await sign(RAW, issuer="other"),
                default=await sign({"value": 7}), null=await sign({"nested": None}))


async def receive(data):
    from tests.support.access import Permissions, application, error, sdk_request
    from tests.support.signing import signed_meta

    auth = Permissions()
    secret = data["secret"]
    app = application(auth, secret=secret, write=True)
    assert app.title == AUDIENCE

    async def check(proof, arguments, *, code="CONFIRMATION_INVALID", **identity):
        meta = signed_meta(secret, app.title, operation=OPERATION, **identity)
        meta["app/confirmation"] = data[proof]
        before = len(auth.calls)
        with sdk_request(app, meta) as mcp:
            result = await mcp.call_tool(TOOL, arguments)
        if code:
            error(result, code)
            assert len(auth.calls) == before
        else:
            assert not result.isError and len(auth.calls) == before + 1

    await check("raw", RAW, subject="other")
    await check("raw", RAW, app="other")
    await check("raw", RAW, kind="service", code="ACCESS_DENIED")
    await check("raw", RAW, scopes=(), code="ACCESS_DENIED")
    await check("raw", {"nested": [1, 2]})
    await check("raw", {"nested": ["2", "1"]})
    for proof in ("expired", "audience", "tool", "operation", "issuer"):
        await check(proof, RAW)
    await check("empty", {"value": 7})
    await check("empty", {"nested": None})
    await check("raw", RAW, code=None)
    await check("raw", RAW)
    await check("empty", {}, code=None)
    await check("default", {"value": 7}, code=None)
    await check("null", {"nested": None}, code=None)
    assert len({context.args_digest for context in auth.calls}) == 4


def main():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    if sys.argv[1:] == ["--receiver"]:
        root = Path.cwd()
        sys.path[:0] = [str(root / "src"), str(root)]
        asyncio.run(receive(json.load(sys.stdin)))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mcp-root", required=True, type=Path)
    parser.add_argument("--mcp-python", required=True, type=Path)
    options = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    # Keep credentials in the private pipe. The receiver has its own locked SDK and app package.
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if key in os.environ}
    env.update(APP_ENV="local", APP_SERVICE_NAME=AUDIENCE, NACOS_ENABLED="false")
    subprocess.run([options.mcp_python.absolute(), "-I", "-B", Path(__file__).resolve(), "--receiver"],
                   input=json.dumps(asyncio.run(issue())), text=True, env=env, check=True, timeout=60,
                   cwd=options.mcp_root / "backend", stdout=subprocess.DEVNULL)
    print("MCP-05 SDK grant checks PASS")


if __name__ == "__main__":
    main()
