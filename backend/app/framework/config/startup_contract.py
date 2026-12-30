"""Read public startup data only. Shipped unchanged with generated projects."""
import json
from pathlib import Path, PurePosixPath
import re


PROFILES = {"java-backend": "application", "python-backend": "application", "agent": "agent",
            "react-frontend": "frontend", "java-service": "service", "python-service": "service"}
DERIVE = {
    "PROJECT_ID": "project_id",
    "APP_NAME": "service_name",
    "SERVER_PORT": "server_port",
    "PUBLIC_PATH": "public_path",
    "DATABASE_NAME": "database_name",
    "AGENT_ID": "agent_id",
    "AGENT_BRIDGE_APP_ID": "agent_id",
    "AUTH_WEB_ORIGINS": "web_origins",
    "AUTH_COOKIE_PATH": "cookie_path",
    "AGENT_BRIDGE_BASE_URL": "bridge_base_url",
    "AGENT_BRIDGE_COOKIE_NAME": "bridge_cookie",
    "AGENT_BRIDGE_ENABLED": "bridge_enabled",
    "AGENT_LIGHT_ENABLED": "light_enabled",
    "AGENT_AUTH_MODE": "agent_auth",
    "AGENT_API_PREFIX": "agent_prefix",
    "API_PROXY_TARGET": "api_proxy",
    "AGENT_PROXY_TARGET": "agent_proxy",
    "AUTH_LOGIN_MODE": "login_mode",
    "REDIS_KEY_PREFIX": "cache_prefix",
    "CACHE_KEY_PREFIX": "cache_prefix",
    "OBSERVABILITY_METRICS_NAMESPACE": "metrics_namespace",
    "DATABASE_TARGET_FILE": "target_file",
    "DATABASE_TYPE": "database_type",
    "DATABASE_USERNAME": "database_user"
}
MODEL = {"OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_API_KEY"}


def unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate key")
    return record


def relative(path):
    parts = path.split("/")
    if (re.search(r'[\\:*?"<>|\x00-\x1f]', path) or any(not p or p.rstrip(". ") != p for p in parts)
            or PurePosixPath(path).is_absolute()):
        raise ValueError("unsafe relative path")
    return path


def public_identity(path, template):
    if path.startswith(".env"):
        return False
    return path in {
        "app-server/src/main/resources/application.yml",
        "app-server/src/main/resources/application-local.yml",
        "app-server/src/main/resources/application-test.yml",
        "app-server/src/main/resources/application-production.yml",
        "docs/database/create-database-and-user.template.sql",
        "src/app/core/config.py", "src/app/observability/config.py", "Dockerfile",
        "compose.yaml", "README.md", "docs/guide.md", "docs/development.md",
        "scripts/linux/project.sh", "scripts/windows/project.ps1",
    }


def validate_shape(value, rule, field="startup.json"):
    """Validate only the keywords used by our fixed, bundled v2 schema."""
    if "anyOf" in rule:
        if value is not None:
            validate_shape(value, rule["anyOf"][1], field)
        return
    if "const" in rule:
        if type(value) is not int or value != rule["const"]:
            raise ValueError(field)
    if "enum" in rule and value not in rule["enum"]:
        raise ValueError(field)
    kind = rule.get("type")
    if not kind:
        return
    if type(value) is not {"object": dict, "array": list, "string": str, "boolean": bool}[kind]:
        raise ValueError(field)
    if kind == "object":
        if set(rule["required"]) - value.keys() or value.keys() - rule["properties"].keys():
            raise ValueError(field + " fields")
        for key, item in value.items():
            validate_shape(item, rule["properties"][key], field + "." + key)
    elif kind == "array":
        if len(value) < rule.get("minItems", 0):
            raise ValueError(field)
        seen = set()
        for index, item in enumerate(value):
            validate_shape(item, rule["items"], f"{field}[{index}]")
            record = json.dumps(item, sort_keys=True)
            if record in seen:
                raise ValueError(field + " duplicate")
            seen.add(record)
    elif kind == "string":
        if not value.isprintable() or (rule.get("minLength") and not value.strip()) or not re.fullmatch(rule.get("pattern", ".*"), value):
            raise ValueError(field)


def parse(text, template, schema):
    try:
        data = json.loads(text, object_pairs_hook=unique)
        if type(data) is not dict or data.get("schema_version") != 2:
            raise ValueError("需要 v2 模板与匹配的初始化器")
        props = schema["properties"]
        validate_shape(data, {**schema, "properties": {**props, "business_inputs": props["inputs"]}})
        if data["template"] != template or data["profile"] != PROFILES[template]:
            raise ValueError("template/profile")
        database = data["database"]
        if (database is not None) != (data["profile"] in {"agent", "application"}):
            raise ValueError("database")
        if database:
            relative(database["dba"])
            if "prepare" not in data["actions"]:
                raise ValueError("actions.prepare")
        for item in data["identity"]:
            path = relative(item["path"])
            if not public_identity(path, template):
                raise ValueError("identity.path")
        for paths in data["upgrade"].values():
            for path in paths:
                relative(path)
            if len({p.casefold() for p in paths}) != len(paths):
                raise ValueError("upgrade duplicate")
        validate_inputs(data)
        return data
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ValueError(f"{template}/startup.json 声明无效，核对版本、字段和来源规则 ({exc})") from None


def load(directory: Path, template, schema):
    path = directory / "startup.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{template}/startup.json 缺失或不是普通文件，请核对模板版本")
    return parse(path.read_text("utf-8-sig"), template, schema)


ENVIRONMENTS = ("local", "test", "production")
DB_KEYS = ("DATABASE_TYPE", "DATABASE_HOST", "DATABASE_PORT", "DATABASE_NAME",
           "DATABASE_USERNAME", "DATABASE_PASSWORD", "DATABASE_SSL_MODE")
SSL_MODES = {"disable", "prefer", "require", "verify-ca", "verify-full"}
FORBIDDEN = {"APP_ENV", "APP_ENV_FILE", "DATABASE_MIGRATION_CREDENTIAL_FILE", "DATABASE__URL",
             "POSTGRESQL_DATABASE_URL", "DATABASE_URL", "FIRST_ADMIN_PASSWORD", "AGENT_MIGRATION_INPUT"}


def valid_value(item, value):
    if value == "":
        return item["empty_allowed"]
    if value in item.get("placeholders", ()):
        return False
    kind = item["kind"]
    if kind == "port":
        return bool(re.fullmatch("[0-9]{1,5}", value)) and 1 <= int(value) <= 65535
    if kind == "integer":
        return bool(re.fullmatch("-?[0-9]+", value))
    if kind == "boolean":
        return value in {"true", "false"}
    if kind == "enum":
        return value in item.get("choices", ())
    if kind == "url":
        return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^\s]+$", value))
    return True


def validate_inputs(data):
    if not {"install", "start", "stop", "status"}.issubset(data["actions"]):
        raise ValueError("actions")
    generators = {"TOKEN_SECRET": "token", "AGENT_BRIDGE_TOKEN": "bridge"}
    framework = {i["key"] for i in data["inputs"]}
    reserved = set(DERIVE) | set(generators) | set(DB_KEYS) | {"FIRST_ADMIN_FILE", "SERVER_HOST",
                                                           "DATABASE_SSL_ROOT_CERT", "DATABASE_MIGRATION_MODE"}
    if any(i["key"] in reserved for i in data["business_inputs"]):
        raise ValueError("business_inputs cannot override framework keys")
    required = {"PROJECT_ID", "APP_NAME", "SERVER_HOST", "SERVER_PORT"}
    if data["database"]:
        required.update(DB_KEYS, ("DATABASE_MIGRATION_MODE", "DATABASE_TARGET_FILE"))
    if data["profile"] == "frontend":
        required.update(("PUBLIC_PATH", "API_PROXY_TARGET", "AGENT_PROXY_TARGET"))
    if missing := required - framework:
        raise ValueError("missing " + ",".join(sorted(missing)))
    items = data["inputs"] + data["business_inputs"]
    names = {i["key"] for i in items}
    if len(names) != len(items) or names & FORBIDDEN:
        raise ValueError("duplicate or forbidden inputs")
    for item in items:
        key = item["key"]
        if old := item.get("renamed_from"):
            if old in names | FORBIDDEN | {"FIRST_ADMIN_FILE"}:
                raise ValueError("renamed_from")
            names.add(old)
        if key in DERIVE and key != "DATABASE_USERNAME" and item.get("derive") != DERIVE[key]:
            raise ValueError("missing derive " + key)
        if "derive" in item and (key not in framework or DERIVE.get(key) != item["derive"]):
            raise ValueError("inputs.derive")
        admin = key == "FIRST_ADMIN_FILE"
        if admin != (item["scope"] == "first_admin") or (admin and (
                item["when"].get("action") != ["admin-init"] or item["kind"] != "file")):
            raise ValueError("first_admin")
        order = ["admin_tty", "admin_file"] if admin else ["process", "environment_private"]
        if any(v != order for v in item["sources"].values()):
            raise ValueError("inputs.sources")
        if item.get("generate") != generators.get(key):
            raise ValueError("inputs.generate")
        secret = item["kind"] == "secret" or key.endswith(("_TOKEN", "_PASSWORD", "_SECRET", "_API_KEY"))
        if secret and not item["sensitive"]:
            raise ValueError("inputs.sensitive")
        if (item["sensitive"] or admin) and (
                item["defaults"] or item.get("derive") or item["scope"] == "public" or data["profile"] == "frontend"):
            raise ValueError("sensitive input")
        if data["profile"] == "frontend" and key.startswith(("DATABASE_", "ORACLE_")):
            raise ValueError("frontend database")
        if item["kind"] == "enum" and not item.get("choices"):
            raise ValueError("choices")
        if key == "DATABASE_SSL_MODE" and set(item.get("choices", ())) != SSL_MODES:
            raise ValueError("DATABASE_SSL_MODE")
        for env, value in item["defaults"].items():
            if not valid_value(item, value):
                raise ValueError("invalid default " + key)
            if env != "local" and key == "DATABASE_MIGRATION_MODE" and value != "validate":
                raise ValueError("migration default")
            if env != "local" and key in {"DATABASE_HOST", "AUTH_WEB_ORIGINS", "AGENT_BRIDGE_BASE_URL",
                                         "API_PROXY_TARGET", "AGENT_PROXY_TARGET"} and re.search(
                    r"localhost|127\.|::1", value, re.I):
                raise ValueError("loopback default")


def environment(argument, process):
    selected = {v for v in (argument, process) if v is not None}
    if len(selected) > 1 or selected.difference(ENVIRONMENTS):
        raise ValueError("APP_ENV 冲突或无效")
    return next(iter(selected), "local")


def effective(key, process, values, default=None):
    return process.get(key, values.get(key, default))


def parse_assignment(line, number, name="环境文件"):
    key, sep, value = line.partition("=")
    key, value = key.strip(" \t"), value.strip(" \t")
    if not sep or not re.fullmatch("[A-Z][A-Z0-9_]*", key):
        raise ValueError(f"{name} 第 {number} 行语法无效：请使用 KEY=VALUE 字面量赋值并移除 shell 语法后重试")
    if value.startswith(("'", '"')):
        if len(value) < 2 or value[-1] != value[0]:
            raise ValueError(f"{name} 第 {number} 行键 {key} 的引号未闭合：请补齐配对引号后重试")
        value = value[1:-1]
    return key, value


def parse_env(text):
    text = text.replace("\r\n", "\n")
    if "\0" in text or "\r" in text or text.startswith("\ufeff"):
        raise ValueError("环境文件编码或换行无效")
    result = {}
    for number, line in enumerate(text.split("\n"), 1):
        line = line.strip(" \t")
        if not line or line.startswith("#"):
            continue
        key, value = parse_assignment(line, number)
        if key in result or key in FORBIDDEN | {"FIRST_ADMIN_FILE"}:
            raise ValueError(f"环境文件第 {number} 行格式错误、重复或键不允许")
        result[key] = value
    return result


def assignment(key, value):
    if any(c in value for c in "\r\n\0"):
        raise ValueError("环境变量含不支持的字符")
    if value != value.strip(" \t") or value.startswith(("'", '"')):
        value = '"' + value + '"'
    return key + "=" + value
