"""Run the MCP template's equipment example on loopback for J01."""

import argparse
import asyncio
import io
import json
import os
import subprocess
import sys
import tarfile
from contextlib import redirect_stdout
from pathlib import Path

import httpx
import uvicorn
from pydantic import BaseModel


def derive(template: Path, root: Path) -> None:
    """Only committed sources and standard, credential-free defaults enter the copy."""
    if any(root.iterdir()):
        raise ValueError("Equipment requires an empty temporary directory")
    archive = subprocess.check_output(
        [
            "git", "archive", "HEAD", "--", "backend", "examples/equipment",
        ],
        cwd=template,
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(root, filter="data")
    os.chdir(root / "backend")
    sys.path[:0] = [str(root), str(root / "backend/src")]
    from examples.equipment import verify

    # Keep stdout available for the template's JSON audit stream.
    with redirect_stdout(sys.stderr):
        verify._enable_example(root / "backend")


def register_public(tools, context) -> None:
    from app.extensions import ResultMeta, ToolMetadata, ToolResultPolicy, build_result_meta
    from app.modules.equipment.service import MOCK_RESULT_SOURCE

    class PublicInfo(BaseModel, extra="forbid"):
        message: str
        result_meta: ResultMeta

    @tools.tool(
        metadata=ToolMetadata(read_only=True),
        structured_output=True,
        result=ToolResultPolicy(),
    )
    async def public_info() -> PublicInfo:
        """Read a fixed public message without accessing any device."""
        return PublicInfo(
            message="J08_PUBLIC_PROBE",
            result_meta=build_result_meta(sources=[MOCK_RESULT_SOURCE], data_time=None),
        )


def observe_source(root: Path) -> None:
    """Record only the correlation fields when a read reaches the mock source."""
    from app.extensions import current_call_context
    from app.modules.equipment import resources

    upstream = resources.build_mock_transport()
    waiting: asyncio.Event | None = None

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal waiting
        call = current_call_context()
        event = {
            "run_id": call.run_id,
            "invocation_id": call.invocation_id,
            "request_id": call.request_id,
        }
        with (root / "source.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(event) + "\n")
        mode_file = root / "mode"
        mode = mode_file.read_text(encoding="utf-8").strip() if mode_file.exists() else "normal"
        if mode == "reverse":
            # A pair of concurrent reads should finish in reverse arrival order.
            if waiting is None:
                waiting = asyncio.Event()
                try:
                    await waiting.wait()
                finally:
                    waiting = None
                await asyncio.sleep(0.25)
            else:
                waiting.set()
        elif mode == "client":
            await asyncio.sleep(1.2)
        elif mode == "timeout":
            await asyncio.sleep(3)  # Exceed the real two-second dependency budget.
        return await upstream.handle_async_request(request)

    resources.build_mock_transport = lambda: httpx.MockTransport(handle)


def observe_writes(root: Path, application_id: str) -> None:
    """Count effects inside the disposable example, never infer writes from client replies."""
    from app.extensions import current_call_context
    from app.modules.equipment import resources

    class Source(resources.Operations):
        def __init__(self):
            super().__init__()
            # Grant the disposable Agent's actual application ID the example user's test scope.
            for table in (self.grants, self.actions):
                for (app, kind, uid), grants in list(table.items()):
                    if app == "agent":
                        table[application_id, kind, uid] = grants.copy()

        async def acknowledge(self, context):
            call = current_call_context()
            mode = (root / "mode").read_text("utf-8")
            self.lose_response = mode in ("lost", "unverified")
            before = self.effects
            try:
                result = await super().acknowledge(context)
            finally:
                event = dict(run_id=call.run_id, invocation_id=call.invocation_id, request_id=call.request_id,
                             operation_id=context.operation_id, count=self.effects - before, total=self.effects)
                with (root / "source.jsonl").open("a", encoding="utf-8") as log:
                    print(json.dumps(event), file=log)
            if mode == "stop_after":
                await asyncio.sleep(0.8)
            return result

    resources.Operations = Source


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("port", type=int)
    args = parser.parse_args()
    root = args.root.resolve()
    derive(args.template, root)
    os.environ.update(
        APP_ENV="local",
        NACOS_ENABLED="false",
        NACOS_REQUIRED="false",
        EQUIPMENT_TIMEOUT_SECONDS="2",
        EQUIPMENT_SOURCE="http",
        EQUIPMENT_HTTP_MOCK_ENABLED="true",
        OBSERVABILITY_LOG_FORMAT="json",
    )
    from app.core.application import create_app
    from app.extensions import BusinessApp, ModuleDefinition
    from app.modules import application

    if application_id := os.getenv("JOINT_WRITE_APP"):
        observe_writes(root, application_id)
    else:
        observe_source(root)
    public = ModuleDefinition("joint", register_public)
    app = create_app(business=BusinessApp((*application.modules, public)))
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="error", access_log=False)


if __name__ == "__main__":
    main()
