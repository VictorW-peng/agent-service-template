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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host")
    parser.add_argument("--port")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Validate production configuration offline")
    action.add_argument("--check-health", action="store_true", help="Probe the running service")
    parser.add_argument("--expected-name")
    parser.add_argument("--expected-version")
    action.add_argument("--show-model-requests", action="store_true", help="Print sensitive model requests locally")
    args = parser.parse_args()
    try:
        from .bootstrap import CheckError, check_production, create_app, create_debug_app, health, server_listener
    except Exception:
        if args.check or args.check_health:
            parser.error("cannot load APP_ENV settings, application manifest or app.business.application")
        raise
    if args.check or args.check_health:
        try:
            if args.check:
                server_listener(args.host, args.port)
                check_production(args.expected_name, args.expected_version)
            else:
                health.check_health(args.host, args.port, args.expected_name, args.expected_version)
        except CheckError as error:
            parser.error(str(error))
        except Exception:
            parser.error("check application.json, SERVER_HOST, SERVER_PORT and AGENT_API_PREFIX")
        return
    if args.expected_name is not None or args.expected_version is not None:
        parser.error("expected identity requires --check or --check-health")
    host, port = server_listener(args.host, args.port)
    app = create_debug_app() if args.show_model_requests else create_app()
    server = AgentServer(app, host=host, port=port)
    try:
        server.run()
    except KeyboardInterrupt:
        # Uvicorn re-raises the captured signal after shutdown.
        pass
    if not server.started:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
