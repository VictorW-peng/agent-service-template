"""Foreground startup commands. Machine output is one sanitised v1 record."""
import asyncio
import contextlib
import io
import json
import logging
import os
import sys
from functools import partial

from .framework.config.environment import CONFIG_KEYS, ENVIRONMENTS
from .framework.config.startup import CONTROL_KEYS, Blocked, config_error, configuration, installation

ACTIONS = {"check", "prepare", "db-inspect", "db-validate", "db-migrate", "db-prepare", "admin-init"}


def offline_guard(event, args):
    # Import-time feature probes (e.g. urllib3 IPv6) must also stay offline.
    if event in {"socket.bind", "socket.connect", "socket.getaddrinfo", "socket.sendto",
                 "os.mkdir", "os.remove", "os.rename", "subprocess.Popen", "os.system"}:
        raise OSError("offline check")
    if event == "open" and args[2] & (os.O_CREAT | os.O_RDWR | os.O_WRONLY | os.O_TRUNC):
        raise OSError("read-only check")


def _password_problem(password):
    # Input feedback only. The light application still validates the complete profile and hashes the password.
    if not isinstance(password, str) or not password.strip():
        return "密码必须是非空字符串，不能全为空白。"
    if "\0" in password:
        return "密码不能包含空字符（NUL）。"
    if password.lower() in {"placeholder", "change_me", "changeme"} or password.startswith("REPLACE_WITH_"):
        return "密码不能使用模板占位值。"
    if len(password) < 8:
        return "密码太短，至少需要 8 个字符。"
    try:
        if len(password.encode("utf-8")) > 72:
            return "密码太长，UTF-8 编码后最多 72 字节。"
    except UnicodeEncodeError:
        return "密码包含无法用 UTF-8 编码的字符。"
    return None


def collect_admin(needs_subject, *, interactive=True):
    from .framework.db.target import read_private
    if "FIRST_ADMIN_FILE" in os.environ:
        data = read_private(os.environ["FIRST_ADMIN_FILE"], secret=True)
        if interactive and (problem := _password_problem(data.get("password"))):
            raise Blocked("FIRST_ADMIN_FILE", problem, "修正一次性文件后运行 admin-init", code="admin")
        return data
    if not interactive or not sys.stdin.isatty() or not sys.__stderr__.isatty():
        raise Blocked("FIRST_ADMIN_FILE", "尚未开通首管", "通过终端或一次性文件运行 admin-init", code="admin")
    import getpass
    import signal
    import warnings

    def read(label):
        return getpass.getpass(f"{label}（输入不回显，Ctrl+C 取消）：", stream=sys.__stderr__)

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        # asyncio.run defers SIGINT until the next await. Interrupt the blocking terminal read immediately.
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            data = dict(username=read("首位管理员用户名"), display_name=read("显示名"))
            if needs_subject:
                data["xinjing_subject"] = read("已核准的芯境主体")
            prompt = ("首位管理员密码至少 8 个字符，UTF-8 最多 72 字节。不能全为空白，不能包含空字符（NUL）"
                      "或使用模板占位值。\n请输入密码")
            while True:
                password = read(prompt)
                problem = _password_problem(password)
                if not problem:
                    return dict(data, password=password)
                prompt = problem + "请重新输入密码"
        except (EOFError, KeyboardInterrupt):
            raise Blocked("FIRST_ADMIN_FILE", "已取消首位管理员输入", "运行 admin-init 继续", code="admin") from None
        except getpass.GetPassWarning:
            raise Blocked("FIRST_ADMIN_FILE", "终端无法隐藏输入", "换用安全终端或一次性文件运行 admin-init",
                          code="admin") from None
        finally:
            signal.signal(signal.SIGINT, previous)


async def database_action(action, report, interactive=False):
    from .bootstrap import application, database_domains, prepare_administrator, sdk_schema
    from .framework.db.errors import DatabaseCertificateError, DatabaseStartupError
    from .framework.db.startup import managed_database
    from .framework.db.target import describe_target, read_target

    business = database_domains(application)
    try:
        async with managed_database(sdk_schema(), business, action) as (engine, result):
            report["databaseState"] = result.state
            bound = True
            if action == "db-inspect":
                target = read_target(["agentscope", "agent_app", *(d.name for d in business)])
                bound = bool(result.database_id and target and target.get("database_id") == result.database_id)
                if not bound or result.state == "upgrade_required":
                    report.update(status="pending", next="prepare")
                if interactive:
                    describe_target(result)
            if bound and result.state in {"validated", "migrated"}:
                report["verified"].append("database")
            if report["adminState"] != "not_applicable" and action not in {"db-migrate", "db-inspect"}:
                try:
                    state = await prepare_administrator(engine, business, write=action in {"admin-init", "prepare"},
                                                        collect=partial(collect_admin, interactive=interactive))
                except Blocked as error:
                    report["adminState"] = "pending" if error.code == "admin" else "blocked"
                    raise
                except DatabaseStartupError:
                    raise
                except Exception:
                    report["adminState"] = "blocked"
                    raise Blocked("FIRST_ADMIN_FILE", "首管、角色、登录通道或受控输入异常",
                                  "独立核查后运行 admin-init，禁止覆盖已有账号", code="admin") from None
                report["adminState"] = state
                if state == "pending":
                    report.update(status="pending", next="admin-init")
                else:
                    report["verified"].append("administrator")
    except DatabaseStartupError as error:
        report["databaseState"] = "blocked"
        remedy = {"target": "核对实际目标与项目归属，禁止自动接管",
                  "history": "核查登记、修订和依赖，确认备份后再运行 db-migrate",
                  "permission": "核对应用登录、域权限与对象属主"}[error.code]
        if isinstance(error, DatabaseCertificateError):
            remedy = "核对服务端证书链、主机名和 DATABASE_SSL_ROOT_CERT 指定的受信根证书"
        stage = error.diagnostic or "数据库预检"
        raise Blocked("database", f"agent {action} 失败，{stage}", remedy, code=error.code) from None


def execute(action, environment, report, interactive=False):
    try:
        installation()
    except Blocked:
        raise
    except Exception:
        raise Blocked("uv.lock", "需要 Python 3.13.x 及锁定依赖", "运行 install", code="dependency") from None
    report["verified"].append("installation")
    try:
        from .framework.db.target import database_inputs
        postgres, light, missing_model = configuration(environment, action, database_inputs)
        controls = {key: os.environ.pop(key) for key in CONTROL_KEYS if key in os.environ}
        try:
            from .bootstrap import check_application, database_domains
            independent = action in {"db-inspect", "db-validate", "db-migrate", "admin-init"}
            business = check_application(action=action, require_model=not independent)
            if action == "check" and postgres:
                from .framework.db.target import read_target
                read_target(["agentscope", "agent_app", *(d.name for d in database_domains(business))])
        finally:
            os.environ.update(controls)
        if business.database is not None and not postgres:
            raise Blocked("DATABASE_TYPE")
    except Blocked:
        raise
    except Exception as error:
        raise config_error(error) from None
    report["verified"].append("configuration")
    if not postgres:
        report["databaseState"] = "not_applicable"
    if not light:
        report["adminState"] = "not_applicable"
    if action == "admin-init" and not light:
        raise Blocked("AGENT_LIGHT_ENABLED", code="admin")
    if action == "db-migrate" and not postgres:
        raise Blocked("DATABASE_TYPE")
    if action == "check":
        report["next"] = "prepare"
    elif postgres:
        asyncio.run(database_action(action, report, interactive))
    return missing_model


def main(args=None):
    args = sys.argv[1:] if args is None else args
    machine = args[-1:] == ["--json"]
    if machine:
        args = args[:-1]
    if len(args) != 2 or args[0] not in ACTIONS or args[1] not in ENVIRONMENTS:
        print("Invalid startup action or environment.", file=sys.stderr)
        return 2
    action, environment = args
    report = dict(protocol=1, service="agent", environment=environment, phase=action, status="ok",
                  code="ok", missing=[], next="", databaseState="unverified", adminState="unknown", verified=[])
    missing_model = False
    # Keep dependency diagnostics off the service command channels.
    previous = logging.root.manager.disable
    try:
        if not CONFIG_KEYS:
            raise Blocked("startup.json", "启动声明不兼容", "核对 v2 声明和工具版本", code="protocol")
        logging.disable(logging.CRITICAL)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            missing_model = execute(action, environment, report, not machine)
    except Blocked as error:
        report.update(status="blocked", code=error.code, missing=[error.item],
                      next={"dependency": "install", "admin": "admin-init"}.get(error.code, ""))
    except Exception:
        report.update(status="failed", code="execution")
    finally:
        logging.disable(previous)
    if machine:
        print(json.dumps(report))
    elif report["status"] == "pending":
        print("尚需处理，请运行", report["next"], environment)
    elif report["status"] == "ok":
        print("检查完成。" if action == "check" else "准备完成。", report["next"])
        if missing_model:
            print("模型尚未配置，暂时无法发送")
    else:
        print("操作未完成。", report["code"], file=sys.stderr)
        for item in report["missing"]:
            print(item["key"], item["reason"], item["remedy"], file=sys.stderr)
    if report["code"] == "protocol":
        return 2
    return int(report["status"] not in {"ok", "pending"})


if __name__ == "__main__":
    if sys.argv[1:2] == ["check"]:
        sys.addaudithook(offline_guard)
    sys.exit(main())
