"""Bootstrap and safely sync one standalone template's local environment. Python 3.13, stdlib only."""
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import warnings

ENVIRONMENTS = ("local", "test", "production")
PENDING = ".startup/setup-local.pending"
KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9_]*")
COMMENT_SLOT = re.compile(r"^#[ \t]*([A-Z][A-Z0-9_]*)[ \t]*=")
ONE_TIME_ENV = (
    "AGENT_MIGRATION_INPUT",
    "FIRST_ADMIN_FILE",
    "FIRST_ADMIN_PASSWORD",
    "DATABASE_MIGRATION_CREDENTIAL_FILE",
)
SELECTOR_KEYS = {"APP_ENV", "APP_ENV_FILE"}
DATABASE_URL_KEYS = {"DATABASE_URL", "DATABASE__URL", "POSTGRESQL_DATABASE_URL"}
RESERVED = SELECTOR_KEYS | set(ONE_TIME_ENV) | DATABASE_URL_KEYS


def forbidden_guidance(name, index, key):
    if key in DATABASE_URL_KEYS:
        return (
            f"{name} 第 {index} 行包含禁止键 {key}：不会自动解析或猜测连接串；"
            f"请删除 {key}，按 startup.json 分字段手工配置数据库连接项"
            "（DATABASE_TYPE、DATABASE_HOST、DATABASE_PORT、DATABASE_NAME、"
            "DATABASE_USERNAME、DATABASE_PASSWORD、DATABASE_SSL_MODE）后重试"
        )
    if key in SELECTOR_KEYS:
        return (
            f"{name} 第 {index} 行包含禁止键 {key}：请从 {name} 删除 {key}，"
            "改由启动命令参数或进程环境变量指定后重试"
        )
    return (
        f"{name} 第 {index} 行包含禁止键 {key}：请从 {name} 删除 {key}，"
        "一次性凭据仅可在对应受控命令进程中临时提供"
    )


def inspect_env(raw, name=".env.local"):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{name} 编码无效：请转换为无 BOM 的 UTF-8 文件后重试") from None
    text = text.replace("\r\n", "\n")
    if text.startswith("\ufeff"):
        raise ValueError(f"{name} 包含 UTF-8 BOM：请转换为无 BOM 的 UTF-8 文件后重试")
    if "\r" in text or "\0" in text:
        raise ValueError(f"{name} 包含孤立回车或空字符：请统一为 LF 或 CRLF 换行并移除异常字符后重试")
    values = {}
    commented = set()
    for index, line in enumerate(text.split("\n"), 1):
        stripped = line.strip(" \t")
        if not stripped:
            continue
        if stripped.startswith("#"):
            slot = COMMENT_SLOT.match(stripped)
            if slot:
                commented.add(slot.group(1))
            continue
        key, sep, value = stripped.partition("=")
        key, value = key.strip(" \t"), value.strip(" \t")
        if not sep or not KEY_PATTERN.fullmatch(key):
            raise ValueError(
                f"{name} 第 {index} 行语法无效：请使用 KEY=VALUE 字面量赋值并移除 shell 语法后重试"
            )
        if key in RESERVED:
            raise ValueError(forbidden_guidance(name, index, key))
        if key in values:
            raise ValueError(f"{name} 第 {index} 行存在重复键 {key}：请保留唯一生效项并删除多余定义后重试")
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f"{name} 第 {index} 行键 {key} 的引号未闭合：请补齐配对引号后重试")
            value = value[1:-1]
        values[key] = value
    return values, commented


def parse(raw, name=".env.local"):
    return inspect_env(raw, name)[0]


def assignment(key, value):
    if any(c in value for c in "\0\r\n"):
        raise ValueError(f"请检查 {key} 的换行：值中不能包含回车、换行或空字符")
    if value != value.strip(" \t") or value.startswith(("'", '"')):
        value = '"' + value + '"'
    return key + "=" + value


def comment_line(purpose):
    return "# " + " ".join(str(purpose).splitlines()).strip()


def render(items, env, edits):
    lines = []
    previous = None
    for item in items:
        group = item.get("group", "配置")
        if group != previous:
            lines.append(f"\n# ===== {group} =====")
            previous = group
        key = item["key"]
        default = None if item.get("sensitive") else item.get("defaults", {}).get(env)
        value = edits.get(key, default) if env == "local" else default
        lines.extend((comment_line(item.get("purpose", key)), assignment(key, value) if value is not None else "# " + key + "="))
    return ("\n".join(lines).lstrip() + "\n").encode()


def append_entries(raw, items, env, stored, commented, edits, blocked_active):
    lines = []
    for item in items:
        key = item["key"]
        if key in stored:
            continue
        if key in blocked_active:
            value = None
        else:
            default = None if item.get("sensitive") else item.get("defaults", {}).get(env)
            value = edits.get(key, default) if env == "local" else default
        if value is None and key in commented:
            continue
        lines.extend((comment_line(item.get("purpose", key)), assignment(key, value) if value is not None else "# " + key + "="))
    if not lines:
        return None
    nl = b"\r\n" if b"\r\n" in raw else b"\n"
    extra = nl.join(line.encode("utf-8") for line in lines)
    return raw + (nl if raw and not raw.endswith(b"\n") else b"") + extra + nl


def git_guard(root):
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
        except OSError:
            raise ValueError("git_unavailable 请安装 Git 并确认已加入 PATH 后重试") from None

    if git("rev-parse", "--show-toplevel").returncode:
        raise ValueError("git_root 请从独立模板的 Git 源码工作区执行；部署产物请使用原启动入口")
    names = [".env." + env for env in ENVIRONMENTS] + [PENDING]
    tracked = git("ls-files", "-z", "--", *names)
    if tracked.returncode:
        raise ValueError("git_unavailable 无法检查 Git 索引，请确认仓库状态正常后重试")
    if tracked.stdout:
        files = [item for item in tracked.stdout.decode("utf-8", "replace").split("\0") if item]
        raise ValueError(
            f"tracked_private 请先执行 git rm --cached -- {' '.join(files)} 解除私有配置跟踪并确认已忽略，切勿提交私有配置"
        )
    ignored = git("check-ignore", "--", *names)
    if ignored.returncode not in (0, 1):
        raise ValueError("git_unavailable 无法检查 Git 忽略规则，请确认仓库状态正常后重试")
    ignored_set = set(ignored.stdout.decode("utf-8", "replace").splitlines())
    missing_ignore = [name for name in names if name not in ignored_set]
    if missing_ignore:
        raise ValueError(
            f"not_ignored 以下私有路径未被 Git 忽略：{', '.join(missing_ignore)}；"
            "请检查 .gitignore 确保忽略 .env.*（保留 !.env.example）与 .startup/ 后重试"
        )


def read(path):
    if (path.is_symlink() or path.is_junction()
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
        raise ValueError(f"{path.name} 必须是普通文件，不能使用符号链接、目录联接或硬链接；请替换后重试")
    return path.read_bytes() if path.exists() else None


def save(root, name, old, data):
    if old == data:
        return
    path = root / name
    with tempfile.NamedTemporaryFile(dir=root / ".startup", delete=False) as file:
        temp = Path(file.name)
        file.write(data)
    try:
        if read(path) != old:
            raise ValueError(f"{name} 在写入过程中已被修改，请重新执行当前命令")
        if old is None:
            os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def load_declaration(root):
    data = json.loads((root / "startup.json").read_text(encoding="utf-8-sig"))
    if data.get("schema_version") != 2:
        raise ValueError("需要 startup.json v2")
    raw_inputs = data.get("inputs")
    raw_business = data.get("business_inputs")
    if not isinstance(raw_inputs, list) or not isinstance(raw_business, list):
        raise ValueError("startup.json 格式无效：inputs 与 business_inputs 必须是数组")
    all_items = raw_inputs + raw_business
    declared_keys = set()
    items = []
    for item in all_items:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            raise ValueError("startup.json 声明项缺少有效的 key")
        key = item["key"]
        if not KEY_PATTERN.fullmatch(key) or key in declared_keys:
            raise ValueError(f"startup.json 存在非法或重复的声明键 {key}；请修正后重试")
        declared_keys.add(key)
        if item.get("scope") == "first_admin":
            continue
        if key in RESERVED:
            raise ValueError(f"startup.json 不能声明禁止键 {key}；请修正后重试")
        items.append(item)
    renames = {}
    for item in items:
        old_key = item.get("renamed_from")
        if old_key is None:
            continue
        if (not isinstance(old_key, str) or not KEY_PATTERN.fullmatch(old_key)
                or old_key in RESERVED or old_key in declared_keys or old_key in renames):
            raise ValueError(f"startup.json 中 {item['key']} 的 renamed_from 声明冲突或无效；请修正后重试")
        renames[old_key] = item["key"]
    return data, items, renames


def collect(items, stored, renames=None):
    old_for_new = {new: old for old, new in (renames or {}).items()}
    effective = {
        i["key"]: os.environ.get(
            i["key"],
            stored.get(i["key"], None if i.get("sensitive") else i.get("defaults", {}).get("local")),
        )
        for i in items
    }
    context = {
        "action": "start", "target": "native", "environment": "local",
        "storage": effective.get("DATABASE_TYPE", "none"),
        "login_mode": effective.get("AUTH_LOGIN_MODE", "local"),
        "bridge": effective.get("AGENT_BRIDGE_ENABLED", "false"),
        "light": effective.get("AGENT_LIGHT_ENABLED", "false"),
        "cache": effective.get("CACHE_TYPE", "database"),
        "first_visit": effective.get("XJ_FIRST_VISIT", "pending"),
        "migration_mode": effective.get("DATABASE_MIGRATION_MODE", "validate"),
    }
    context["role"] = "agent"
    context["session_owner"] = ("agent" if context["light"] == "true" else
                                "backend" if context["bridge"] == "true" else "none")
    edits, missing, blank = {}, [], []
    interactive = sys.stdin.isatty()
    ask_database = (
        interactive
        and context["storage"] in ("postgresql", "oracle")
        and any(effective.get(k) is None for k in ("DATABASE_USERNAME", "DATABASE_PASSWORD"))
    )
    for item in items:
        if not all(context.get(k) in choices for k, choices in item.get("when", {}).items()):
            continue
        key = item["key"]
        value = effective[key]
        has_legacy = old_for_new.get(key) in stored and key not in stored
        if value is None and item.get("generate") == "token":
            if has_legacy:
                missing.append(key)
            else:
                edits[key] = secrets.token_urlsafe(48)
            continue
        if item.get("required") != "blocking":
            continue
        if value is not None:
            if not value and not item.get("empty_allowed"):
                blank.append(key)
            elif (ask_database and key in ("DATABASE_HOST", "DATABASE_PORT", "DATABASE_NAME")
                  and key not in stored and key not in os.environ and not has_legacy):
                answer = input(f"{item.get('purpose', key)} {key} [{value}] ").strip()
                if answer:
                    edits[key] = answer
            continue
        if has_legacy:
            missing.append(key)
            continue
        if interactive:
            prompt = f"{item.get('purpose', key)} {key} > "
            answer = getpass.getpass(prompt) if item.get("sensitive") else input(prompt).strip()
            if answer:
                edits[key] = answer
                continue
        missing.append(key)
    return edits, missing, blank


def sync_environment(root, mode="setup"):
    git_guard(root)
    state = root / ".startup"
    if state.is_symlink() or state.is_junction() or (state.exists() and not state.is_dir()):
        raise ValueError(".startup 必须是普通目录，不能使用符号链接、目录联接或普通文件；请修正后重试")
    data, items, renames = load_declaration(root)
    originals = {env: read(root / (".env." + env)) for env in ENVIRONMENTS}
    pending = read(root / PENDING)
    ready = all(raw is not None for raw in originals.values()) and pending is None

    parsed, commented = {}, {}
    for env, raw in originals.items():
        if raw is None:
            parsed[env], commented[env] = {}, set()
        else:
            parsed[env], commented[env] = inspect_env(raw, f".env.{env}")

    declared = {i["key"] for i in items}
    notices = []
    blocked_by_env = {env: set() for env in ENVIRONMENTS}
    for env in ENVIRONMENTS:
        stored_env = parsed[env]
        obsolete = sorted(stored_env.keys() - declared - renames.keys())
        if obsolete:
            print(f"提示：.env.{env} 保留未声明的配置项：" + ", ".join(obsolete))
        for old_key, new_key in renames.items():
            if old_key in stored_env and new_key in stored_env:
                raise ValueError(
                    f".env.{env} 存在新旧键冲突：{old_key} 与 {new_key} 同时存在；"
                    f"请确认保留 {new_key} 并删除旧键 {old_key} 后重试"
                )
            if old_key in stored_env:
                blocked_by_env[env].add(new_key)
                notices.append((f".env.{env}", old_key, new_key))
    for old_key, new_key in renames.items():
        if old_key in os.environ and new_key in os.environ:
            raise ValueError(
                f"进程环境存在新旧键冲突：{old_key} 与 {new_key} 同时存在；请移除旧键 {old_key} 后重试"
            )
        if old_key in os.environ:
            notices.append(("进程环境", old_key, new_key))

    edits, missing, blank = collect(items, parsed["local"], renames)
    if blank:
        raise ValueError("必填项已显式留空，请核对进程或 .env.local 并补齐有效值后重试：" + ", ".join(blank))

    writes = {}
    for env, raw in originals.items():
        active = [i for i in items if env in i.get("when", {}).get("environment", ENVIRONMENTS)]
        if raw is None:
            writes[env] = render(active, env, edits if env == "local" else {})
        else:
            updated = append_entries(
                raw, active, env, parsed[env], commented[env], edits, blocked_by_env[env]
            )
            if updated is not None:
                writes[env] = updated

    if mode == "setup":
        write_pending = (pending is None) or (bool(writes) and pending != b"installed\n")
    else:
        write_pending = (not ready) and (pending is None)

    if writes or write_pending:
        git_guard(root)
        state.mkdir(exist_ok=True)
        if write_pending:
            save(root, PENDING, pending, b"configure\n")
        for env, content in writes.items():
            save(root, ".env." + env, originals[env], content)
            verb = "已准备" if originals[env] is None else "已补齐"
            print(f"{verb} .env.{env}")

    for source, old_key, new_key in notices:
        print(
            f"提示：{source} 包含旧键 {old_key}（已改名为 {new_key}），已保留原项；"
            f"请手工核对并迁移为 {new_key} 后删除旧键 {old_key}"
        )

    if missing:
        old_for_new = {new: old for old, new in renames.items()}
        migrated = [f"{old_for_new[k]}->{k}" for k in missing if old_for_new.get(k) in parsed["local"]]
        hint = f"（检测到旧键 {', '.join(migrated)}，请手工迁移为新键并删除旧键）" if migrated else ""
        raise ValueError("请补齐 .env.local 或进程配置后重试：" + ", ".join(missing) + hint)
    return data, ready


def configure(root):
    return sync_environment(root, "setup")[0]["actions"]


def service(root, *args):
    if os.name == "nt":
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ".\\service.ps1"]
    else:
        command = ["bash", "service.sh"]
    env = os.environ.copy()
    if args[0] == "install":
        data = json.loads((root / "startup.json").read_text(encoding="utf-8-sig"))
        for item in data["inputs"] + data["business_inputs"]:
            env.pop(item["key"], None)
            old_key = item.get("renamed_from")
            if isinstance(old_key, str):
                env.pop(old_key, None)
    if os.name == "nt":
        env.pop("PSModulePath", None)
    if args[0] == "status":
        result = subprocess.run(command + list(args), cwd=root, env=env, capture_output=True)
        if result.returncode != 3:
            raise ValueError("依赖需要更新，请先停止本机服务并确认 status 为已停止，再运行 update local")
        return
    result = subprocess.run(command + list(args), cwd=root, env=env)
    if result.returncode:
        raise SystemExit(result.returncode)


def dependencies_current(root):
    venv = root / ".venv"
    if venv.is_symlink() or venv.is_junction():
        raise ValueError("本机 .venv 不能使用链接")
    if not (venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")).is_file():
        return False
    # Match the all-groups install without resolving, downloading or modifying the environment.
    check = ["uv", "sync", "--locked", "--check", "--offline", "--no-python-downloads",
             "--all-groups", "--no-install-project"]
    return subprocess.run(check, cwd=root, env=dict(os.environ, UV_PROJECT_ENVIRONMENT=str(venv)),
                          capture_output=True).returncode == 0


def main():
    root = Path(__file__).resolve().parents[1]
    if sys.version_info[:2] != (3, 13):
        raise ValueError("本机开发向导需要 Python 3.13.x")
    if sys.argv[1:] not in (["setup"], ["launch"], ["update"]):
        return 2
    phase_arg = sys.argv[1]
    for key in (*ONE_TIME_ENV, *DATABASE_URL_KEYS):
        if key in os.environ:
            raise ValueError(f"请先移除环境变量 {key} 后再执行本地向导")
    if os.environ.get("APP_ENV", "local") != "local" or "APP_ENV_FILE" in os.environ:
        raise ValueError("仅支持独立模板本地环境，请移除 APP_ENV_FILE 或使用原启动命令")
    if any((p / "project-manifest.json").exists() for p in (root, root.parent, root.parent.parent)):
        raise ValueError("已装配的项目请使用项目根目录的 dev start")
    warnings.simplefilter("error", getpass.GetPassWarning)

    install_update = phase_arg == "update" and not dependencies_current(root)
    if install_update:
        service(root, "status")
    data, ready = sync_environment(root, phase_arg)
    actions = data["actions"]
    marker = root / PENDING
    phase = read(marker)

    if phase_arg == "launch" and ready:
        return 0
    if phase_arg == "setup" or install_update or (phase_arg == "launch" and phase != b"installed\n"):
        service(root, "install")
    if phase is not None:
        save(root, PENDING, phase, b"installed\n")
    if phase_arg != "launch":
        print("本地配置和依赖已同步。下一步执行 start local。")
        return 0
    if "prepare" in actions:
        service(root, "prepare", "local")
    marker.unlink()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        sys.exit("已取消，请在交互终端中执行 setup local 或 update local")
    except (OSError, KeyError, TypeError, UnicodeError, json.JSONDecodeError):
        sys.exit("无法准备本地配置，请核对 startup.json、文件权限及工具链")
    except ValueError as error:
        sys.exit(str(error))
