"""Offline checks shared by the service scripts and independent commands."""
import os
import re
import sys

from .environment import CONFIG_KEYS, load_environment, resolve_server_listener
from .paths import ROOT

CONTROL_KEYS = {"FIRST_ADMIN_FILE", "DATABASE_MIGRATION_CREDENTIAL_FILE"}


class Blocked(Exception):
    def __init__(self, key, reason="缺失或无效", remedy="核对当前服务的环境配置", *, code="config"):
        self.code = code
        self.item = {"key": key, "reason": reason, "source": "agent", "remedy": remedy}
        super().__init__(key)


def installation():
    if sys.version_info[:2] != (3, 13):
        raise Blocked("python", "需要 Python 3.13.x", "使用本平台的 install", code="dependency")
    import tomllib
    from importlib.metadata import distributions
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    locked = {(canonicalize_name(i["name"]), i["version"]) for i in lock["package"]}
    installed = {canonicalize_name(d.name): d for d in distributions() if d.name}
    sdk = installed["agentscope"].locate_file("agentscope/app/storage/_sql/_alembic/versions")
    for revision in ("0001_initial", "0002_mcps_skills", "0003_channels", "0004_sops", "0005_voice_profiles"):
        if not (sdk / (revision + ".py")).is_file():
            raise Blocked("agentscope", "安装包缺少修订", "核对锁定的 AgentScope wheel", code="dependency")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    pending = [Requirement(item) for item in project["dependencies"]]
    seen = set()
    while pending:
        requirement = pending.pop()
        name = canonicalize_name(requirement.name)
        dist = installed.get(name)
        if (dist is None or (name, dist.version) not in locked or
                not requirement.specifier.contains(dist.version, prereleases=True)):
            raise Blocked("uv.lock", "依赖未按锁安装", "运行 install", code="dependency")
        for extra in {"", *requirement.extras}:
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            for item in dist.requires or ():
                child = Requirement(item)
                if child.marker is None or child.marker.evaluate({"extra": extra}):
                    pending.append(child)


def database_mode():
    value = os.getenv("DATABASE_MIGRATION_MODE", "auto" if os.getenv("APP_ENV", "local") == "local" else "validate")
    if value not in ("auto", "validate", "disabled"):
        raise Blocked("DATABASE_MIGRATION_MODE", remedy="选择 auto、validate 或 disabled")
    return value


def configuration(environment, action, database_inputs):
    if os.environ.setdefault("APP_ENV", environment) != environment:
        raise Blocked("APP_ENV", "动作与进程环境冲突")
    for key in CONTROL_KEYS:
        if key in os.environ and not (
            key == "FIRST_ADMIN_FILE" and action in {"admin-init", "prepare"} or
            key == "DATABASE_MIGRATION_CREDENTIAL_FILE" and action == "db-migrate"
        ):
            raise Blocked(key, "不属于当前作用域", "仅传给独立受控动作")
    load_environment(ROOT)
    resolve_server_listener(os.environ)
    for switch in ("AGENT_LIGHT_ENABLED", "AGENT_BRIDGE_ENABLED"):
        if os.getenv(switch, "false") not in {"true", "false"}:
            raise Blocked(switch, remedy="明确选择 true 或 false")
    light = os.getenv("AGENT_LIGHT_ENABLED", "false") == "true"
    if (environment != "local" or light) and os.getenv("AGENT_AUTH_MODE", "required") != "required":
        raise Blocked("AGENT_AUTH_MODE")
    if not light and "FIRST_ADMIN_FILE" in os.environ:
        raise Blocked("FIRST_ADMIN_FILE", "仅轻量首管开通可提供")
    postgres = database_inputs(required=light or environment == "production")
    if os.getenv("AGENT_BRIDGE_ENABLED") == "true":
        if os.getenv("AGENT_API_PREFIX", "/api") != "/api" or light:
            raise Blocked("AGENT_API_PREFIX")
        origin = os.getenv("AGENT_BRIDGE_BASE_URL", "")
        if not origin or os.getenv("AGENT_CONTAINER") == "1" and not origin.startswith("https://"):
            raise Blocked("AGENT_BRIDGE_BASE_URL", remedy="容器需提供受信 HTTPS 地址，或改用原生回环")
    from .settings import PROJECT, missing_settings
    if environment == "production" and action in {"check", "prepare", "db-prepare"}:
        if missing_settings():
            raise Blocked(missing_settings()[0])
        workspace = os.getenv("AGENT_WORKSPACE_DIR", "")
        if not workspace or not (ROOT / workspace).is_dir() or not os.access(ROOT / workspace, os.R_OK | os.X_OK):
            raise Blocked("AGENT_WORKSPACE_DIR")
    if (not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", PROJECT.get("name", ""))
            or not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", PROJECT.get("version", ""))):
        raise Blocked("application.json")
    return postgres, light, bool(missing_settings())


def config_error(error):
    # Never propagate values, exception messages, paths or user-defined names.
    for token in re.findall(r"[A-Z][A-Z0-9_]+", str(error)):
        if token in CONFIG_KEYS | CONTROL_KEYS | {"APP_ENV"}:
            return Blocked(token)
    return Blocked("agent", remedy="核对业务声明和环境文件")
