"""Run the single-worker API with an explicit pre-drain step for SSE."""
import argparse
import os

import uvicorn


class AgentServer(uvicorn.Server):
    def __init__(self, app, *, host="127.0.0.1", port=0, shutdown_timeout: float | None = None):
        if shutdown_timeout is None:
            from .bootstrap import resolve_shutdown_timeout
            shutdown_timeout = resolve_shutdown_timeout(os.environ)
        # Align HTTP draining with AGENT_SHUTDOWN_TIMEOUT_SECONDS. Runs are
        # interrupted immediately, integration admission stops, and lifespan
        # drains remaining in-flight calls within the same shared budget.
        super().__init__(uvicorn.Config(app, host=host, port=port, workers=1, lifespan="on",
                                        access_log=False, timeout_graceful_shutdown=shutdown_timeout))

    def handle_exit(self, sig, frame):
        state = getattr(self.config.app, "state", None)
        if state is not None:
            state.shutting_down = True
        return super().handle_exit(sig, frame)

    async def shutdown(self, sockets=None):
        # Uvicorn drains HTTP responses before calling lifespan shutdown.
        # Immediately mark unhealthy (/api/health -> 503), interrupt SSE streams,
        # and stop new integration call admissions before draining.
        state = getattr(self.config.app, "state", None)
        if state is not None:
            state.shutting_down = True
            runs = getattr(state, "runs", None)
            if runs is not None:
                runs.begin_shutdown()
            supervisor = getattr(state, "supervisor", None)
            if supervisor is not None:
                supervisor.stop_admission()
            mcp_service = getattr(state, "mcp_service", None)
            if mcp_service is not None:
                mcp_service.begin_shutdown()
                remaining = supervisor.remaining_shutdown_seconds() if supervisor is not None else None
                await mcp_service.close_nacos(timeout=remaining)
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
    action.add_argument("--show-model-requests", action="store_true", help="Print local model request counts without message bodies")
    args = parser.parse_args()
    if {"FIRST_ADMIN_FILE", "DATABASE_MIGRATION_CREDENTIAL_FILE", "AGENT_MIGRATION_INPUT"} & os.environ.keys():
        parser.error("remove task inputs before starting the service")
    checking = args.check or args.check_health
    try:
        from .bootstrap import (
            CheckError, bind_environment, check_production, config_error, create_app, create_debug_app,
            health, server_listener,
        )
    except Exception:
        if checking:
            parser.error("cannot load APP_ENV settings, application manifest or app.business.application")
        raise
    try:
        if not args.check_health:
            bind_environment(action="check" if args.check else "start")
    except Exception as error:
        if checking:
            key = config_error(error).item["key"]
            if key != "agent":
                parser.error("invalid " + key)
            parser.error("cannot load APP_ENV settings, application manifest or app.business.application")
        raise
    if checking:
        try:
            if args.check:
                host, port = server_listener(args.host, args.port)
                check_production(args.expected_name, args.expected_version, server_host=host, server_port=port)
            else:
                health.check_health(args.host, args.port, args.expected_name, args.expected_version)
        except CheckError as error:
            parser.error(str(error))
        except Exception as error:
            key = config_error(error).item["key"]
            if key != "agent":
                parser.error("invalid " + key)
            parser.error("check application.json, SERVER_HOST, SERVER_PORT and AGENT_API_PREFIX")
        return
    if args.expected_name is not None or args.expected_version is not None:
        parser.error("expected identity requires --check or --check-health")
    host, port = server_listener(args.host, args.port)
    app = (
        create_debug_app(server_host=host, server_port=port)
        if args.show_model_requests
        else create_app(server_host=host, server_port=port)
    )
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
