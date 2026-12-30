"""Validate the selected database before any network access."""
import ipaddress
import json
import os
import re
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from ..config.paths import ROOT
from ..config.startup import Blocked, database_mode


def database_inputs(required=False):
    database_mode()
    project = os.getenv("PROJECT_ID", "")
    if project and not re.fullmatch("[a-z][a-z0-9]*(-[a-z0-9]+)*", project):
        raise Blocked("PROJECT_ID")
    if "POSTGRESQL_DATABASE_URL" in os.environ:
        raise Blocked("DATABASE_TYPE", remedy="移除旧连接串并配置数据库分字段")
    storage = os.getenv("DATABASE_TYPE")
    if storage == "sqlite" and not required and os.getenv("APP_ENV", "local") == "local" and not (
            os.getenv("AGENT_BRIDGE_ENABLED") == "true" or os.getenv("AGENT_LIGHT_ENABLED") == "true"):
        return False
    if storage != "postgresql":
        raise Blocked("DATABASE_TYPE")
    from .connection import database_url
    database_url()
    target = os.getenv("DATABASE_TARGET_FILE", "")
    if not project:
        raise Blocked("PROJECT_ID")
    if not target.strip() or target != target.strip():
        raise Blocked("DATABASE_TARGET_FILE", remedy="指定服务私有目录内的目标文件")
    path = ROOT / target
    if path.is_symlink() or path.exists() and not path.is_file():
        raise Blocked("DATABASE_TARGET_FILE")
    return True


def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return data


def read_private(path, *, secret=False):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or any(
            p.is_symlink() or p.is_junction() for p in path.parents):
        raise ValueError("Expected private file")
    with path.open("rb") as handle:
        stat = os.fstat(handle.fileno())
        if stat.st_size > 65536 or secret and os.name == "posix" and stat.st_mode & 0o077:
            raise ValueError("Expected restricted private file")
        data = json.loads(handle.read().decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object")
    return data


def _identifier(value):
    return isinstance(value, str) and value.strip() == value and value and value.isprintable()


def _route(item):
    if not isinstance(item, dict) or set(item) != {"host", "port", "server_addr", "server_port", "database_oid"}:
        return False
    if not all(type(item[k]) is int and 0 < item[k] <= limit for k, limit in (
            ("port", 65535), ("server_port", 65535), ("database_oid", 4294967295))):
        return False
    return (_identifier(item["host"]) and isinstance(item["server_addr"], str)
            and str(ipaddress.ip_address(item["server_addr"])) == item["server_addr"])


def target_file():
    return ROOT / os.environ["DATABASE_TARGET_FILE"]


def read_target(schemas):
    path = target_file()
    if not path.exists() and not path.is_symlink():
        return None
    try:
        data = read_private(path)
        fields = {"format", "project_id", "environment", "instance_id", "database_name",
                  "dedicated", "domains", "approved_routes"}
        if "approved_empty_schemas" in data:
            fields.add("approved_empty_schemas")
            reserved = data["approved_empty_schemas"]
            excluded = {"agentscope", "agent_app", "light_app", "project_meta", "information_schema",
                        "java_framework_history", "java_business_history", *schemas}
            if (not isinstance(reserved, list) or not all(
                    isinstance(s, str) and re.fullmatch("[a-z][a-z0-9_]{0,62}", s)
                    and not s.startswith("pg_") and s not in excluded for s in reserved)
                    or len(set(reserved)) != len(reserved)):
                raise ValueError()
        if "database_id" in data:
            if str(UUID(data["database_id"])) != data["database_id"]:
                raise ValueError()
            fields.add("database_id")
        routes = data.get("approved_routes")
        if (set(data) != fields or type(data["format"]) is not int or data["format"] != 1
                or data["project_id"] != os.environ["PROJECT_ID"]
                or data["environment"] != os.getenv("APP_ENV", "local")
                or not all(_identifier(data[k]) for k in ("database_name", "instance_id"))
                or type(data["dedicated"]) is not bool
                or not isinstance(data["domains"], list) or sorted(data["domains"]) != sorted(schemas)
                or not isinstance(routes, list) or not routes or not all(map(_route, routes))
                or len({tuple(sorted(r.items())) for r in routes}) != len(routes)):
            raise ValueError()
        return data
    except (OSError, AttributeError, ValueError, TypeError, KeyError):
        raise Blocked("DATABASE_TARGET_FILE", "目标文件与当前项目、环境或域不一致", "请独立核对目标授权", code="target") from None


async def endpoint(conn, target):
    from .catalog import require
    from .migrations import check_server

    await check_server(conn)
    row = (await conn.execute(text("""
        SELECT session_user AS login,current_user AS effective,current_database() AS database_name,
               oid::bigint AS database_oid,host(inet_server_addr()) AS server_addr,
               inet_server_port() AS server_port,pg_backend_pid() AS pid,pg_is_in_recovery() AS standby
        FROM pg_database WHERE datname=current_database()
    """))).one()
    url = conn.engine.url
    route = dict(host=url.host, port=url.port or 5432, server_addr=row.server_addr,
                 server_port=row.server_port, database_oid=row.database_oid)
    require(row.login == row.effective == url.username and row.database_name == url.database and
            not row.standby and _route(route), "Database endpoint or login mismatch", code="target")
    if target:
        require(route in target["approved_routes"] and row.database_name == target["database_name"],
                "Database route mismatch", code="target")
    return row, route


def prepare_binding(target, selected, *, initial=False):
    """Exercise the same atomic write path before DDL. Never touch a bound directory."""
    current = read_target(selected)
    if current == target and target.get("database_id"):
        return target
    if current and current.get("database_id") and current == dict(target, database_id=current["database_id"]):
        return current
    if current != target and not (initial and current is None):
        raise Blocked("DATABASE_TARGET_FILE", "目标批准已经变更", code="target")
    try:
        _write_target(target, target)
    except (OSError, ValueError):
        raise Blocked("DATABASE_TARGET_FILE", "首次准备需可写目标目录", "在可写挂载中执行 prepare", code="permission") from None
    return target


def save_binding(target, database_id):
    binding = dict(target, database_id=database_id)
    if target.get("database_id"):
        if target != binding:
            raise Blocked("DATABASE_TARGET_FILE", code="target")
        return
    _write_target(target, binding)


def _write_target(target, binding):
    import tempfile
    path = target_file()
    if any(p.is_symlink() or p.is_junction() for p in path.parents):
        raise Blocked("DATABASE_TARGET_FILE", code="target")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = None
    try:
        payload = json.dumps(binding, ensure_ascii=False, indent=2).encode("utf-8")
        if binding == target and path.exists():
            # The pre-DDL replacement must preserve the operator's approval byte for byte.
            original = path.read_bytes()
            if json.loads(original.decode("utf-8"), object_pairs_hook=unique) != target:
                raise Blocked("DATABASE_TARGET_FILE", code="target")
            payload = original
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False) as f:
            stage = Path(f.name)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(stage, path)
        except FileExistsError:
            current = read_private(path)
            if current == binding and "database_id" in binding:
                return
            if current != target or "database_id" in current:
                raise Blocked("DATABASE_TARGET_FILE", "目标冲突", "请核对已有绑定", code="target")
            # Preserve an approved runtime group's read bit, never copy public or write permissions.
            approved = path.stat()
            if os.name == "posix" and approved.st_mode & 0o040:
                if stage.stat().st_gid != approved.st_gid:
                    raise Blocked("DATABASE_TARGET_FILE", "绑定目录须继承受控读取组", code="permission")
                stage.chmod(0o640)
            os.replace(stage, path)
    finally:
        if stage:
            stage.unlink(missing_ok=True)


def _address(host, port):
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"


def describe_target(result):
    import sys
    row = result.server
    if sys.__stderr__ and _identifier(row.database_name):
        entry = _address(result.route["host"], result.route["port"])
        server = _address(row.server_addr, row.server_port)
        route = f"连接入口 {entry}"
        if entry != server:
            route += f"，PostgreSQL 服务端 {server}"
        print(route, file=sys.__stderr__)
        print("数据库", row.database_name, "OID", row.database_oid, "项目", os.environ["PROJECT_ID"],
              "环境", os.environ["APP_ENV"], file=sys.__stderr__)


def confirm_target(result, selected):
    import sys
    row = result.server
    if (os.getenv("APP_ENV") == "production" or not sys.stdin.isatty() or not sys.__stderr__.isatty()
            or not _identifier(row.database_name) or not _route(result.route)):
        raise Blocked("DATABASE_TARGET_FILE", "尚未批准实际数据库", "在本机终端确认或由部署方提供受控目标", code="target")
    print("请与 Infra 核对实测开发或测试专库。禁止将已有业务库作为空库接管。", file=sys.__stderr__)
    describe_target(result)
    print("确认专用目标请输入 yes，其他输入取消。", file=sys.__stderr__, flush=True)
    if sys.stdin.readline().strip() != "yes":
        raise Blocked("DATABASE_TARGET_FILE", "未确认数据库", "重新运行 prepare", code="target")
    return dict(format=1, project_id=os.environ["PROJECT_ID"], environment=os.environ["APP_ENV"],
                instance_id=result.instance_id or f"{row.server_addr}:{row.server_port}",
                database_name=row.database_name,
                dedicated=True, domains=list(selected), approved_routes=[result.route])
