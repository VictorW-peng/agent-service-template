"""Run the single-worker API with an explicit pre-drain step for SSE."""
import argparse

import uvicorn


class AgentServer(uvicorn.Server):
    def __init__(self, app, *, host="127.0.0.1", port=0):
        # This bounds only HTTP draining (e.g. a stalled upload). Runs are
        # interrupted immediately, and lifespan cleanup still runs afterwards.
        super().__init__(uvicorn.Config(app, host=host, port=port, workers=1, lifespan="on",
                                        access_log=False, timeout_graceful_shutdown=2))

    async def shutdown(self, sockets=None):
        # Uvicorn drains HTTP responses before calling lifespan shutdown.
        # An idle SSE response would otherwise wait for that very shutdown.
        self.config.app.state.runs.begin_shutdown()
        await super().shutdown(sockets)


def main():
    from .bootstrap import create_app, create_debug_app, server_listener

    host, port = server_listener()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=host)
    parser.add_argument("--port", type=int, default=port)
    parser.add_argument("--show-model-requests", action="store_true", help="Print sensitive model requests locally")
    args = parser.parse_args()
    app = create_debug_app() if args.show_model_requests else create_app()
    server = AgentServer(app, host=args.host, port=args.port)
    try:
        server.run()
    except KeyboardInterrupt:
        # Uvicorn re-raises the captured signal after shutdown.
        pass
    if not server.started:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
