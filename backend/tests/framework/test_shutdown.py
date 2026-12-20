"""Exercise real Uvicorn signal handling while a client keeps an SSE socket open."""
import asyncio
import multiprocessing
import signal
import socket
import unittest
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.request import urlopen


def serve(pipe):
    from fastapi import Depends, FastAPI, Request
    from app.framework.runtime.access import Access

    from app.framework.api.events import api
    from app.framework.db.store import Store
    from app.framework.runtime.runs import Runs
    from app.serve import AgentServer
    from support.store_fixture import make_store_engine

    async def interrupt():
        await asyncio.to_thread(pipe.recv)
        # Deliver SIGINT only to this process, including on Windows.
        signal.raise_signal(signal.SIGINT)

    @asynccontextmanager
    async def lifespan(app):
        engine = await make_store_engine()
        try:
            store = Store(engine, "test")
            runs = app.state.runs = Runs(store, AsyncMock(), AsyncMock())
            store = store.for_owner(access.owner)
            ids = await store.accept("test")
            await store.finish(ids["run_id"], "completed", state={})
            pipe.send(ids["session_id"])
            trigger = asyncio.create_task(interrupt())
            try:
                yield
            finally:
                await runs.close()
                await trigger
                pipe.send("closed")
        finally:
            await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    access = Access.development("test")

    async def identify(request: Request):
        request.state.access = access

    app.include_router(api, dependencies=[Depends(identify)])

    @app.post("/upload")
    async def upload(request: Request):
        pipe.send("reading")
        await request.body()

    server = AgentServer(app)
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            pipe.send(listener.getsockname()[1])
            server.run(sockets=[listener])
    except KeyboardInterrupt:
        pass


class ShutdownTests(unittest.TestCase):
    def test_default_servers_disable_raw_request_access_logs(self):
        from app.serve import AgentServer

        with patch("uvicorn.Config.configure_logging"):
            self.assertFalse(AgentServer(object()).config.access_log)
        nginx = Path(__file__).resolve().parents[3] / "frontend" / "nginx.conf"
        self.assertRegex(nginx.read_text(encoding="utf-8"), r"(?m)^\s*access_log off;$")

    @contextmanager
    def running_server(self):
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe()
        self.addCleanup(parent.close)
        process = context.Process(target=serve, args=(child,))
        process.start()
        child.close()
        try:
            self.assertTrue(parent.poll(60))
            port = parent.recv()
            self.assertTrue(parent.poll(15))
            sid = parent.recv()
            yield port, sid, parent, process
        finally:
            if process.is_alive():
                process.kill()
                process.join()
            process.close()

    def interrupt(self, pipe, process):
        pipe.send("interrupt")
        process.join(8)
        self.assertEqual(process.exitcode, 0)
        self.assertEqual(pipe.recv(), "closed")

    def test_sigint_drains_idle_sse_before_lifespan_cleanup(self):
        with self.running_server() as (port, sid, pipe, process):
            with urlopen(f"http://127.0.0.1:{port}/api/sessions/{sid}/events?live=1", timeout=10) as stream:
                self.assertTrue(any(line.startswith(b"event: stream.ready") for line in stream))
                self.interrupt(pipe, process)
                self.assertIn(b'"type": "stream.ready"', stream.read())

    def test_stalled_upload_cannot_block_lifespan_cleanup(self):
        with self.running_server() as (port, _, pipe, process):
            with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
                client.sendall(b"POST /upload HTTP/1.1\r\nHost: localhost\r\nContent-Length: 10\r\n\r\nx")
                self.assertTrue(pipe.poll(10))
                self.assertEqual(pipe.recv(), "reading")
                self.interrupt(pipe, process)
