"""Bootstrap one source template before its first local run. Python 3.13, stdlib only."""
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
RESERVED = {"APP_ENV", "APP_ENV_FILE", "FIRST_ADMIN_FILE", "FIRST_ADMIN_PASSWORD",
            "DATABASE_MIGRATION_CREDENTIAL_FILE", "DATABASE_URL", "DATABASE__URL",
            "POSTGRESQL_DATABASE_URL"}


def parse(raw):
    values = {}
    text = raw.decode("utf-8").replace("\r\n", "\n")
    if "\r" in text or "\0" in text or text.startswith("\ufeff"):
        raise ValueError("请检查 .env.local 编码及换行")
    for index, line in enumerate(text.split("\n"), 1):
        line = line.strip(" \t")
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key, value = key.strip(" \t"), value.strip(" \t")
        if (not sep or not re.fullmatch("[A-Z][A-Z0-9_]*", key)
                or key in RESERVED or key in values):
            raise ValueError(f"请检查 .env.local 第 {index} 行的键或重复项")
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f"请检查 .env.local 第 {index} 行的引号")
            value = value[1:-1]
        values[key] = value
    return values


def assignment(key, value):
    if any(c in value for c in "\0\r\n"):
        raise ValueError(f"请检查 {key} 的换行")
    if value != value.strip(" \t") or value.startswith(("'", '"')):
        value = '"' + value + '"'
    return key + "=" + value


def render(items, env, edits):
    lines = []
    previous = None
    for item in items:
        group = item.get("group", "配置")
        if group != previous:
            lines.append(f"\n# ===== {group} =====")
            previous = group
        key = item["key"]
        default = None if item["sensitive"] else item["defaults"].get(env)
        value = edits.get(key, default)
        lines.extend(("# " + item["purpose"], assignment(key, value) if value is not None else "# " + key + "="))
    return ("\n".join(lines).lstrip() + "\n").encode()


def git_guard(root):
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
        except OSError:
            raise ValueError("git_unavailable 请检查 Git 安装和 PATH") from None

    if git("rev-parse", "--show-toplevel").returncode:
        raise ValueError("git_root 请从模板的 Git 工作区执行")
    names = [".env." + env for env in ENVIRONMENTS] + [PENDING]
    tracked = git("ls-files", "-z", "--", *names)
    if tracked.returncode:
        raise ValueError("git_unavailable 无法检查 Git 索引")
    if tracked.stdout:
        raise ValueError("tracked_private 请先解除私有配置的 Git 跟踪")
    ignored = git("check-ignore", "--", *names)
    if ignored.returncode not in (0, 1):
        raise ValueError("git_unavailable 无法检查 Git 忽略规则")
    if set(ignored.stdout.decode().splitlines()) != set(names):
        raise ValueError("not_ignored 请在 .gitignore 中忽略 .env.* 和 .startup/")


def read(path):
    if (path.is_symlink() or path.is_junction()
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
        raise ValueError("私有文件必须是普通文件，不能使用链接")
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
            raise ValueError("配置已被修改，请重新执行 setup local")
        if old is None:
            os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def collect(items, stored):
    effective = {i["key"]: os.environ.get(i["key"], stored.get(i["key"], i["defaults"].get("local")))
                 for i in items}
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
    edits, missing = {}, []
    interactive = sys.stdin.isatty()
    ask_database = (interactive and context["storage"] in ("postgresql", "oracle")
                    and any(effective.get(k) is None for k in ("DATABASE_USERNAME", "DATABASE_PASSWORD")))
    for item in items:
        if not all(context.get(k) in choices for k, choices in item["when"].items()):
            continue
        key = item["key"]
        value = effective[key]
        if value is None and item.get("generate") == "token":
            edits[key] = secrets.token_urlsafe(48)
            continue
        if item["required"] != "blocking":
            continue
        if value is not None:
            if not value and not item["empty_allowed"]:
                missing.append(key)
            elif (ask_database and key in ("DATABASE_HOST", "DATABASE_PORT", "DATABASE_NAME")
                  and key not in stored and key not in os.environ):
                answer = input(f"{item['purpose']} {key} [{value}] ").strip()
                if answer:
                    edits[key] = answer
            continue
        if interactive:
            prompt = f"{item['purpose']} {key} > "
            answer = getpass.getpass(prompt) if item["sensitive"] else input(prompt).strip()
            if answer:
                edits[key] = answer
                continue
        missing.append(key)
    return edits, missing


def configure(root):
    git_guard(root)
    state = root / ".startup"
    if state.is_symlink() or state.is_junction():
        raise ValueError(".startup 不能使用链接")
    data = json.loads((root / "startup.json").read_text(encoding="utf-8-sig"))
    if data["schema_version"] != 2:
        raise ValueError("需要 startup.json v2")
    items = [i for i in data["inputs"] + data["business_inputs"] if i["scope"] != "first_admin"]
    if any(i["key"] in RESERVED or not re.fullmatch("[A-Z][A-Z0-9_]*", i["key"]) for i in items):
        raise ValueError("请检查 startup.json 的配置项")
    originals = {e: read(root / (".env." + e)) for e in ENVIRONMENTS}
    old = originals["local"]
    stored = parse(old or b"")
    pending = read(root / PENDING)
    edits, missing = collect(items, stored)
    if any(key in stored or key in os.environ for key in missing):
        raise ValueError("必填项已显式留空，请核对进程或 .env.local " + ", ".join(missing))
    writes = {}
    for env, raw in originals.items():
        if raw is None:
            active = [i for i in items if env in i["when"].get("environment", ENVIRONMENTS)]
            writes[env] = render(active, env, edits if env == "local" else {})
        elif env == "local" and edits:
            nl = b"\r\n" if b"\r\n" in raw else b"\n"
            extra = nl.join(assignment(k, v).encode() for k, v in edits.items())
            writes[env] = raw + (nl if raw and not raw.endswith(b"\n") else b"") + extra + nl
    git_guard(root)
    state.mkdir(exist_ok=True)
    if writes or pending is None:
        save(root, PENDING, pending, b"configure\n")
    for env, content in writes.items():
        save(root, ".env." + env, originals[env], content)
        print(f"已准备 .env.{env}")
    if missing:
        raise ValueError("请补齐 .env.local 或进程配置后重试 " + ", ".join(missing))
    return data["actions"]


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
    if os.name == "nt":
        env.pop("PSModulePath", None)
    result = subprocess.run(command + list(args), cwd=root, env=env)
    if result.returncode:
        raise SystemExit(result.returncode)


def main():
    root = Path(__file__).resolve().parents[1]
    if sys.version_info[:2] != (3, 13):
        raise ValueError("本机开发向导需要 Python 3.13.x")
    if sys.argv[1:] not in (["setup"], ["launch"]):
        return 2
    if os.environ.get("APP_ENV", "local") != "local" or "APP_ENV_FILE" in os.environ:
        raise ValueError("仅支持独立模板本地环境，请移除 APP_ENV_FILE 或使用原启动命令")
    if any((p / "project-manifest.json").exists() for p in (root, root.parent, root.parent.parent)):
        raise ValueError("已装配的项目请使用项目根目录的 dev start")
    warnings.simplefilter("error", getpass.GetPassWarning)
    actions = configure(root)
    marker = root / PENDING
    phase = read(marker)
    if phase != b"installed\n" or sys.argv[1] == "setup":
        service(root, "install")
        save(root, PENDING, phase, b"installed\n")
    if sys.argv[1] == "setup":
        print("本地配置和依赖已准备。下一步执行 start local。")
    else:
        if "prepare" in actions:
            service(root, "prepare", "local")
        marker.unlink()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        sys.exit("已取消，请在交互终端中执行 setup local")
    except (OSError, KeyError, TypeError, UnicodeError, json.JSONDecodeError):
        sys.exit("无法准备本地配置，请核对 startup.json、文件权限及工具链")
    except ValueError as error:
        sys.exit(str(error))
