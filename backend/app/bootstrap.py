"""Load and check the business entry before opening external dependencies."""
import asyncio
import os
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from inspect import iscoroutinefunction, isfunction, signature
from pathlib import Path
from tempfile import TemporaryFile

from agentscope.agent import Agent
from agentscope.app.storage import AgentData
from fastapi import APIRouter
from pydantic import BaseModel, TypeAdapter
from sqlalchemy.exc import SQLAlchemyError

from .framework.config.settings import (
    api_prefix as configured_api_prefix,
    PROJECT, TEMPLATE_VERSION, TimeoutSettings, auth_mode, bind_environment, missing_settings,
    resolve_window, server_listener,
)
from .framework.config import health, settings
from .framework.config.health import CheckError
from .framework.config.environment import resolve_shutdown_timeout, validate_composition
from .framework.config.paths import skills_directory, static_mcp_file, workspace_directory
from .framework.integrations import (
    AppResources,
    ExecutionPolicy,
    ExecutionSupervisor,
    ResourceRegistry,
    load_execution_policy,
)
from .framework.db.target import database_inputs
from .framework.config.startup import Blocked, config_error
from .framework.agentscope.schema import sdk_schema
from .framework.db.startup import postgres_database as open_database, runtime_database
from .framework.extensions import (
    AccessPolicy, Branding, BusinessApp, BusinessPrompts, BusinessSchema, ContextPolicy,
    OutputType, knowledge_plan,
)
from .framework.mcp_service import (
    CompiledMCPTool,
    MAX_OUTPUT_BYTES_LIMIT,
    MCPServiceSettings,
    build_mcp_service,
    compile_exposed_tools,
    load_mcp_service_settings,
    requires_mcp_confirmation_secret,
    validate_mcp_business_config,
)
from .framework.outputs import compile_output_types
from .framework.knowledge.config import KnowledgeConfig, load_config
from .framework.knowledge.weknora import open_knowledge
from .framework.agentscope.context.prompt import compile_business_prompts
from .framework.agentscope.results import compile_tool_results
from .framework.agentscope.policies import compile_policies


_DEFAULT_BUSINESS = object()


def load_application(*, action="start") -> BusinessApp:
    settings.ensure_environment(action=action)
    from . import business

    # Only the shipped declaration has a factory. Project declarations and
    # explicit host overrides must retain their own access policy.
    declared = globals().get("application", business.application)
    agent = getattr(business, "agent", None)
    if declared is getattr(agent, "_template_application", _DEFAULT_BUSINESS):
        return agent.build_application()
    return declared


def __getattr__(name):
    if name == "application":
        from .business import application
        return application
    raise AttributeError(name)


def postgres_database(business=None):
    return open_database(sdk_schema(), business)


def database_domains(business):
    result = []
    if os.getenv("AGENT_LIGHT_ENABLED", "false") == "true":
        from .business import light
        result.append(light.schema)
    if business.database is not None and all(business.database is not d for d in result):
        if business.database.name == "light_app":
            raise ValueError("Reserved identity domain light_app")
        result.append(business.database)
    return tuple(result)


async def migrate():
    async with postgres_database(database_domains(load_application()) or None):
        pass


async def prepare_administrator(engine, business, *, write, collect):
    from functools import partial

    from .business.light import bootstrap_admin, load_settings
    from .framework.db.startup import administrator_transaction

    selected = load_settings(os.environ)
    execute = partial(administrator_transaction, engine, sdk_schema(), business, locked=write)
    current = await execute(partial(bootstrap_admin.state, settings=selected))
    if current == "ready" or not write:
        return current
    data = collect(bootstrap_admin.needs_subject(selected))
    profile = bootstrap_admin.validate(data, selected)
    return await execute(partial(bootstrap_admin.create, settings=selected, profile=profile))


def reviewed_dispatch(binding):
    """Pin the shipped dispatch-only branch. Custom compositions need a separate review."""
    if type(binding).__module__ != "app.business.tooling":
        return None
    from hashlib import sha256
    from inspect import getsource
    from .business import tooling
    from .framework.agentscope.outline import ReviewedDispatch

    dispatch = getattr(tooling, "LedgerDispatch", None)
    if type(binding) is not getattr(tooling, "LedgerBinding", None) or not isinstance(dispatch, type):
        return None
    try:
        version = sha256((getsource(type(binding)) + getsource(dispatch)).encode()).hexdigest()
    except (OSError, TypeError):
        return None
    if version != "0a47aeb3bf046c2b262daed2b98e3b15a4bd6f31e5c4b482d20479cac6c21e57":
        return None
    return ReviewedDispatch(dispatch, version)


def validate_business(business: BusinessApp) -> None:
    if not isinstance(business, BusinessApp):
        raise ValueError("app.business.application must be a BusinessApp")
    if not isinstance(business.agent, AgentData):
        raise ValueError("app.business.application.agent must be AgentData")
    if business.prompts is not None and not isinstance(business.prompts, BusinessPrompts):
        raise ValueError("app.business.application.prompts must be BusinessPrompts")
    branding = business.branding
    if not isinstance(branding, Branding):
        raise ValueError("app.business.application.branding must be Branding")
    if branding.name is not None and not isinstance(branding.name, str):
        raise ValueError("app.business.application.branding.name must be a string")
    if not isinstance(branding.welcome, str):
        raise ValueError("app.business.application.branding.welcome must be a string")
    if not isinstance(branding.suggestions, tuple) or not all(isinstance(s, str) for s in branding.suggestions):
        raise ValueError("app.business.application.branding.suggestions must be a tuple of strings")
    tools = business.local_tools
    if not isinstance(tools, tuple) or not all(isfunction(tool) for tool in tools):
        raise ValueError("app.business.application.local_tools must be a tuple of functions")
    if len({tool.__name__ for tool in tools}) != len(tools):
        raise ValueError("app.business.application.local_tools contains duplicate names")
    if (not isinstance(business.public_thinking_tools, tuple)
            or any(not isfunction(fn) or fn not in tools for fn in business.public_thinking_tools)):
        raise ValueError("public_thinking_tools must be a tuple of registered local tools")
    output_types = business.output_types
    if not isinstance(output_types, tuple) or not all(isinstance(item, OutputType) for item in output_types):
        raise ValueError("app.business.application.output_types must be a tuple of OutputType")
    if not isinstance(business.tool_results, Mapping):
        raise ValueError("app.business.application.tool_results must be a mapping")
    if not isinstance(business.agent_cls, type) or not issubclass(business.agent_cls, Agent):
        raise ValueError("app.business.application.agent_cls must be an Agent subclass")
    if (access := business.access) is not None:
        if not isinstance(access, AccessPolicy):
            raise ValueError("app.business.application.access must be an AccessPolicy")
        for name, args in (("resolve", (None,)), ("decide", (None, None)), ("knowledge_scope", (None, None))):
            fn = getattr(access, name)
            if name == "knowledge_scope" and fn is None:
                continue
            if not iscoroutinefunction(fn):
                raise ValueError(f"app.business.application.access.{name} must be async")
            try:
                signature(fn).bind(*args)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"app.business.application.access.{name} must accept {len(args)} arguments") from exc
    if (resolver := business.open_original) is not None:
        if not iscoroutinefunction(resolver):
            raise ValueError("app.business.application.open_original must be async")
        try:
            signature(resolver).bind(None, None)
        except (TypeError, ValueError) as exc:
            raise ValueError("app.business.application.open_original must accept login and source") from exc
    if (policy := business.context) is not None:
        if not isinstance(policy, ContextPolicy):
            raise ValueError("app.business.application.context must be a ContextPolicy")
        schema = policy.schema
        if (not isinstance(schema, type) or not issubclass(schema, BaseModel)
                or not schema.model_config.get("strict") or not schema.model_config.get("frozen")
                or schema.model_config.get("extra") != "forbid"):
            raise ValueError("app.business.application.context.schema must be strict, frozen and forbid extras")
        if not iscoroutinefunction(policy.authorize):
            raise ValueError("app.business.application.context.authorize must be async")
        try:
            signature(policy.authorize).bind(None, None)
        except (TypeError, ValueError) as exc:
            raise ValueError("app.business.application.context.authorize must accept request and context") from exc
    if business.bind is not None:
        if iscoroutinefunction(business.bind):
            raise ValueError("app.business.application.bind must be synchronous")
        try:
            signature(business.bind).bind(None)
        except (TypeError, ValueError) as exc:
            raise ValueError("app.business.application.bind must accept a run") from exc
    if (factory := business.memory) is not None:
        if iscoroutinefunction(factory) or (not isinstance(factory, type)
                                            and iscoroutinefunction(getattr(factory, "__call__", None))):
            raise ValueError("app.business.application.memory must be synchronous")
        try:
            signature(factory).bind(None)
        except (TypeError, ValueError) as exc:
            raise ValueError("app.business.application.memory must accept an owner") from exc
    if (resources := business.resources) is not None:
        if not callable(resources) or iscoroutinefunction(resources) or (
            not isinstance(resources, type) and iscoroutinefunction(getattr(resources, "__call__", None))
        ):
            raise ValueError("app.business.application.resources must be synchronous")
        try:
            signature(resources).bind(None)
        except (TypeError, ValueError) as exc:
            raise ValueError("app.business.application.resources must accept a registry") from exc
    if business.router is not None and not isinstance(business.router, APIRouter):
        raise ValueError("app.business.application.router must be an APIRouter")
    if business.database is not None and not isinstance(business.database, BusinessSchema):
        raise ValueError("app.business.application.database must be BusinessSchema")
    validate_mcp_business_config(business)


@dataclass(frozen=True, kw_only=True)
class _RuntimeSettings:
    auth_mode: str
    generation: dict
    window: settings.Window
    timeouts: TimeoutSettings
    token_limit: int | None
    static_bindings: dict
    skills_dir: Path | None
    knowledge: KnowledgeConfig | None
    execution_policy: ExecutionPolicy
    shutdown_timeout: float
    supervisor: ExecutionSupervisor
    resources: AppResources
    mcp_service: MCPServiceSettings
    compiled_mcp_tools: tuple[CompiledMCPTool, ...]


def _runtime_settings(
    app,
    business,
    debug_model_requests,
    catalog_factory,
    *,
    server_host: str | None = None,
    server_port: int | None = None,
    require_model: bool = True,
) -> _RuntimeSettings:
    from .framework.agentscope.generation import official_endpoint, resolve_generation, thinking_field
    from .framework.agentscope.tools import validate_internal_names, validate_tool_resources
    from .framework.agentscope.skills.catalog import validate_skill_policies
    from .framework.tools.static_mcp import load_static

    if "DATABASE_MIGRATION_CREDENTIAL_FILE" in os.environ or "FIRST_ADMIN_FILE" in os.environ:
        raise CheckError("Controlled inputs are forbidden in a web process")
    validate_composition(os.environ, name=settings.APP_ENV, prefix=getattr(app.state, "api_prefix", None))
    token_limit = settings.run_token_limit(os.getenv("AGENT_RUN_TOKEN_LIMIT"))
    mode = auth_mode(debug_model_requests=debug_model_requests)
    if mode == "required" and business.access is None:
        raise CheckError("app.business.application.access is required for formal authentication")
    generation = resolve_generation(business, os.environ)
    app.state.thinking_field = thinking_field(os.environ)
    if official_endpoint(os.getenv("OPENAI_BASE_URL")) and app.state.thinking_field is None:
        import warnings
        warnings.warn("官方直连未启用思考正文。删除 MODEL_THINKING_PARAM 或将其改为 thinking.type。",
                      UserWarning, stacklevel=2)
    if os.getenv("MODEL_THINKING_DESCRIPTION") not in (None, "", "none"):
        raise ValueError("MODEL_THINKING_DESCRIPTION 已移除，请删除旧配置并核验 MODEL_THINKING_PARAM")
    from .framework.db.thinking import retention_days
    retention_days()
    window = resolve_window(os.environ, generation, business.agent.chat_config.context_config)
    timeouts = TimeoutSettings()
    shutdown_timeout = resolve_shutdown_timeout(os.environ)
    supervisor = ExecutionSupervisor(shutdown_timeout)
    execution_policy = load_execution_policy(os.environ).with_supervisor(supervisor)
    resources = AppResources()
    if business.resources is not None:
        registry = ResourceRegistry(
            resources,
            execution=execution_policy,
            environment=settings.APP_ENV,
        )
        business.resources(registry)
        registry.freeze()
    validate_tool_resources(business.local_tools, resources)
    app.state.missing = missing_settings()
    if require_model and settings.APP_ENV == "production":
        if app.state.missing:
            raise CheckError("missing " + ", ".join(app.state.missing))
        if not os.getenv("AGENT_WORKSPACE_DIR", "").strip():
            raise CheckError("AGENT_WORKSPACE_DIR must be explicitly configured")
    branding = business.branding
    suggestions = os.getenv("AGENT_SUGGESTIONS")
    app.state.branding = {
        "name": os.getenv("AGENT_DISPLAY_NAME") or branding.name or PROJECT["name"],
        "welcome": os.getenv("AGENT_WELCOME") or branding.welcome,
        "suggestions": (TypeAdapter(list[str]).validate_json(suggestions, strict=True)
                        if suggestions else branding.suggestions),
    }
    static = {} if catalog_factory else load_static(static_mcp_file())
    skills_dir = skills_directory()
    validate_internal_names(business.local_tools, static, skills_enabled=skills_dir is not None)
    policies = app.state.tool_policies
    policies.validate_bindings(binding for binding, _ in static.values())
    packages = validate_skill_policies(skills_dir, policies.validate_script)
    policies.validate_script_requirements(packages)
    knowledge = load_config()
    knowledge_plan(knowledge, business.knowledge)
    mcp_service = load_mcp_service_settings(
        os.environ,
        app_env=settings.APP_ENV,
        app_name=settings.PROJECT["name"],
        api_prefix=getattr(app.state, "api_prefix", None) or configured_api_prefix(),
        server_host=server_host,
        server_port=server_port,
        has_custom_verifier=business.mcp_delegation_verifier is not None,
        requires_confirmation_secret=requires_mcp_confirmation_secret(business.exposed_mcp_tools),
    )
    compiled_mcp_tools = (
        compile_exposed_tools(
            business,
            max_output_bytes=mcp_service.max_output_bytes,
            registered_resources=resources,
        )
        if (mcp_service.enabled or business.exposed_mcp_tools)
        else ()
    )
    return _RuntimeSettings(auth_mode=mode, generation=generation, window=window, timeouts=timeouts,
                            token_limit=token_limit, static_bindings=static, skills_dir=skills_dir,
                            knowledge=knowledge, execution_policy=execution_policy,
                            shutdown_timeout=shutdown_timeout, supervisor=supervisor,
                            resources=resources, mcp_service=mcp_service,
                            compiled_mcp_tools=compiled_mcp_tools)


def check_application(*, require_model=True, action="check"):
    """Resolve startup declarations without entering lifespan or opening resources."""
    app = create_app(action=action)
    _runtime_settings(app, app.state.business, False, None, require_model=require_model)
    return app.state.business


def check_production(
    expected_name,
    expected_version,
    *,
    server_host: str | None = None,
    server_port: int | None = None,
):
    health.check_identity(expected_name, expected_version)
    try:
        settings.ensure_environment(action="check")
        if settings.APP_ENV != "production":
            raise CheckError("APP_ENV must be production")
        app = create_app(action="check", server_host=server_host, server_port=server_port)
        _runtime_settings(
            app,
            app.state.business,
            False,
            None,
            server_host=server_host,
            server_port=server_port,
        )
    except CheckError:
        raise
    except Exception as error:
        # Business validators and parsing errors can contain untrusted input.
        key = config_error(error).item["key"]
        if key != "agent":
            raise CheckError(f"invalid {key}") from None
        raise CheckError("invalid app.business.application or runtime settings") from None
    try:
        database_inputs(required=True)
    except Blocked as error:
        raise CheckError("invalid " + error.item["key"]) from None
    try:
        workspace = workspace_directory()
        if not os.access(workspace, os.R_OK | os.X_OK):
            raise CheckError("AGENT_WORKSPACE_DIR is not accessible")
        with TemporaryFile(dir=workspace) as probe:
            probe.write(b"check")
    except OSError:
        raise CheckError("AGENT_WORKSPACE_DIR must be a writable directory") from None


def create_app(*, business: BusinessApp = _DEFAULT_BUSINESS, database=None, catalog_factory=None,
               action="start", debug_model_requests=False, api_prefix: str | None = None,
               server_host: str | None = None, server_port: int | None = None):
    from .framework.agentscope.service import open_agent_service
    from .framework.api.app import build_app
    from .framework.api.errors import unavailable
    from .framework.db.mcp_store import DBMCPStore
    from .framework.db.store import Store
    from .framework.runtime.observation_log import console_logging
    from .framework.runtime.runs import Runs
    from .framework.agentscope.tools import public_tools, validate_local_tools
    from .framework.tools.catalog import open_catalog

    if business is _DEFAULT_BUSINESS:
        business = load_application(action=action)
    else:
        settings.ensure_environment(action=action)
    prefix = configured_api_prefix(api_prefix)
    if api_prefix is not None:
        validate_composition(os.environ, name=settings.APP_ENV, prefix=prefix)
    application_router = verify_admin = None
    if os.getenv("AGENT_LIGHT_ENABLED", "false") != "false":
        from .business.agent import bind_application

        # The instance's transaction factory becomes available during lifespan startup.
        business, application_router, verify_admin = bind_application(
            business, lambda: app.state.business_transaction(), prefix
        )
    validate_business(business)
    prompts = compile_business_prompts(business)
    output_types = compile_output_types(business.output_types)
    policies = compile_policies(business)
    tool_results = compile_tool_results(business)
    if output_types:
        from .framework.agentscope.structured import INTERNAL_TOOL_NAME
        for index, tool in enumerate(business.local_tools):
            if getattr(tool, "__name__", None) == INTERNAL_TOOL_NAME:
                raise ValueError(
                    f"app.business.application.local_tools[{index}] ({tool.__name__}): "
                    "name is reserved for structured output")
    validate_local_tools(
        business.local_tools,
        tool_results,
        policies=policies,
        declared_resources=frozenset() if business.resources is None else None,
    )
    if business.exposed_mcp_tools:
        compile_exposed_tools(
            business,
            max_output_bytes=MAX_OUTPUT_BYTES_LIMIT,
            registered_resources=frozenset() if business.resources is None else None,
        )
    mcp_enabled = os.getenv("AGENT_MCP_SERVICE_ENABLED", "").strip().lower() == "true"

    @asynccontextmanager
    async def lifespan(app):
        runtime = _runtime_settings(
            app,
            business,
            debug_model_requests,
            catalog_factory,
            server_host=server_host,
            server_port=server_port,
        )
        if debug_model_requests:
            print("警告：仅记录模型调用计数，不输出敏感请求内容。", flush=True)
        supervisor = runtime.supervisor
        execution_policy = runtime.execution_policy
        resources = runtime.resources
        app.state.supervisor = supervisor
        app.state.resources = resources
        app.state.shutting_down = False
        app.state.mcp_service_enabled = runtime.mcp_service.enabled
        app.state.mcp_service = None
        try:
            await resources.start()
            tools = catalog_factory() if catalog_factory else open_catalog(
                local_tools=business.local_tools, call_timeout=runtime.timeouts.mcp_call,
                static_bindings=runtime.static_bindings, allow_tool=policies.allow_tool,
                validate_policy=policies.validate_remote)
            db = database() if database else runtime_database(sdk_schema(), app.state.domains or None)
            async with (open_knowledge(runtime.knowledge) as knowledge, console_logging(),
                        db as (engine, url), tools as catalog):
                app.state.knowledge = knowledge
                app.state.open_original = business.open_original
                app.state.business_transaction = engine.begin
                if verify_admin is not None:
                    await verify_admin(app.state.business_transaction)
                app.state.catalog = catalog
                app.state.public_tools = lambda: public_tools(catalog, policies=policies, structured_enabled=bool(output_types),
                                                             skills_enabled=runtime.skills_dir is not None)
                async with open_agent_service(engine, url, catalog, business, transaction=engine.begin,
                                              timeouts=runtime.timeouts, generation=runtime.generation,
                                              thinking_field=app.state.thinking_field,
                                              window=runtime.window, knowledge=knowledge,
                                              debug_model_requests=debug_model_requests,
                                              output_types=output_types, tool_results=tool_results, policies=policies,
                                              skills_dir=runtime.skills_dir, prompts=prompts,
                                              resources=resources,
                                              execution_policy=execution_policy) as service:
                    app.state.app_id = service.agent_id
                    app.state.auth_mode = runtime.auth_mode
                    app.state.access_policy = business.access
                    app.state.timeouts = runtime.timeouts
                    from .framework.agentscope.outline import policy_stamp
                    service.reviewed_dispatch = reviewed_dispatch(business.bind)
                    store = Store(engine, service.agent_id, thinking_policy=policy_stamp(
                        business, prompts, (PROJECT["version"], TEMPLATE_VERSION), app.state.thinking_field,
                        tool_rules=tool_results, dispatch=service.reviewed_dispatch))
                    runs = app.state.runs = Runs(store, service, service, dump_context=ContextPolicy.dump,
                                                token_limit=runtime.token_limit, timeout=runtime.timeouts.run,
                                                confirmation_timeout=runtime.timeouts.confirmation,
                                                app_name=PROJECT["name"],
                                                app_version=PROJECT["version"], template_version=TEMPLATE_VERSION)
                    await runs.restore()
                    mcp_handle = None
                    if runtime.mcp_service.enabled:
                        mcp_store = DBMCPStore(engine, service.agent_id)
                        mcp_handle = build_mcp_service(
                            settings=runtime.mcp_service,
                            compiled_tools=runtime.compiled_mcp_tools,
                            store=mcp_store,
                            app_id=service.agent_id,
                            app_name=PROJECT["name"],
                            app_version=PROJECT["version"],
                            resources=resources,
                            execution_policy=execution_policy,
                            access_decide=business.access.decide if business.access is not None else None,
                            access_timeout=runtime.timeouts.access,
                            delegation_verifier=business.mcp_delegation_verifier,
                        )
                        await mcp_handle.start()
                        app.state.mcp_service = mcp_handle
                    from .framework.db.thinking import cleanup
                    expiry = asyncio.create_task(cleanup(store))
                    try:
                        yield
                    finally:
                        expiry.cancel()
                        await asyncio.gather(expiry, return_exceptions=True)
                        app.state.shutting_down = True
                        if mcp_handle is not None:
                            mcp_handle.begin_shutdown()
                        supervisor.stop_admission()
                        if mcp_handle is not None:
                            await mcp_handle.close_nacos(timeout=supervisor.remaining_shutdown_seconds())
                        await supervisor.shutdown()
                        if mcp_handle is not None:
                            await mcp_handle.close(timeout=supervisor.remaining_shutdown_seconds())
                            app.state.mcp_service = None
                        await runs.close()
        finally:
            app.state.shutting_down = True
            supervisor.stop_admission()
            await supervisor.shutdown()
            await resources.close()

    health_headers = {}
    if settings.APP_ENV in {"local", "test"}:
        health_headers = {"X-App-Project": os.environ["PROJECT_ID"], "X-App-Env": settings.APP_ENV,
                          "X-App-Service": "agent"}
    app = build_app(name=PROJECT["name"], version=PROJECT["version"], template_version=TEMPLATE_VERSION,
                     health_headers=health_headers,
                     lifespan=lifespan, business=business, api_prefix=prefix, mcp_enabled=mcp_enabled,
                     output_types=tuple({"name": item.name, "description": item.description}
                                        for item in output_types.values()),
                     output_type_names=frozenset(output_types))
    if application_router is not None:
        if os.getenv("AUTH_LOGIN_MODE") == "xinjing":
            # Starlette otherwise copies the full query into a 307 for noncanonical entry paths.
            app.router.redirect_slashes = False
        app.include_router(application_router, prefix="/api")
    app.state.business = business
    app.state.domains = database_domains(business)
    app.state.api_prefix = prefix
    app.state.tool_policies = policies
    app.state.supervisor = None
    app.state.resources = AppResources()
    app.state.shutting_down = False
    app.state.mcp_service = None
    app.state.mcp_service_enabled = mcp_enabled
    # Business routes can own SQLAlchemy operations outside the template store.
    app.add_exception_handler(SQLAlchemyError, unavailable)
    return app


def create_debug_app(*, server_host: str | None = None, server_port: int | None = None):
    return create_app(debug_model_requests=True, server_host=server_host, server_port=server_port)
