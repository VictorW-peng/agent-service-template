"""Shared by the runtime and the dependency-free source packager."""
import os
import re
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path

ENVIRONMENTS = ("local", "test", "production")
_CREDENTIALS = re.compile(r"(?:^|_)(?:API_KEY|TOKEN|SECRET|USERNAME|PASSWORD|AUTH_VALUE|DATABASE_URL)$")
_DESCRIPTION = re.compile(r"#.*[\u4e00-\u9fff].*，单位：[^，]+，(非敏感|敏感)")


@dataclass(frozen=True)
class StandardFile:
    path: Path
    values: dict[str, str]


def _read(path: Path, *, standard: bool = False) -> dict[str, str]:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path}: expected a regular file")
    lines = path.read_text("utf-8").splitlines()
    values = {}
    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key) or key in values:
            raise ValueError(f"{path}:{index + 1}: invalid or duplicate variable")
        value = value.strip()
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f"{path}:{index + 1}: unclosed quoted value for {key}")
            value = value[1:-1]
        values[key] = value
        if not standard:
            continue
        description = _DESCRIPTION.fullmatch(lines[index - 1].strip()) if index else None
        if not description:
            raise ValueError(f"{path}:{index + 1}: {key} requires a Chinese description, unit and sensitivity")
        sensitive = description[1] == "敏感"
        if _CREDENTIALS.search(key) and not sensitive:
            raise ValueError(f"{path}: {key} must be marked sensitive")
        if sensitive and value:
            raise ValueError(f"{path}: {key} must be empty")
    return values


def standard_files(root: Path) -> list[StandardFile]:
    files = []
    for name in ENVIRONMENTS:
        path = root / f".env.{name}"
        values = _read(path, standard=True)
        if values.get("APP_ENV") != name:
            raise ValueError(f"{path}: APP_ENV must be {name}")
        mode = "development" if name == "local" else "required"
        if values.get("AGENT_AUTH_MODE") != mode:
            raise ValueError(f"{path}: AGENT_AUTH_MODE must be {mode}")
        if files and values.keys() != files[0].values.keys():
            raise ValueError(f"{path}: keys differ from {files[0].path}")
        files.append(StandardFile(path, values))
    return files


def load_environment(root: Path, environ: MutableMapping[str, str] = os.environ) -> str:
    name = environ.get("APP_ENV", "local")
    if name not in ENVIRONMENTS:
        raise ValueError("APP_ENV must be local, test or production")
    if environ.get("PYTHON_DOTENV_DISABLED") == "1":
        return name
    path = root / f".env.{name}"
    standard = _read(path)
    if standard.get("APP_ENV") != name:
        raise ValueError(f"{path}: APP_ENV must be {name}")
    override = root / f".env.{name}.local"
    private = _read(override) if override.exists() else {}
    if private.get("APP_ENV", name) != name:
        raise ValueError(f"{override}: APP_ENV must be {name}")
    for key, value in (standard | private).items():
        environ.setdefault(key, value)
    return name


def resolve_server_listener(environ: Mapping[str, str]) -> tuple[str, int]:
    host = environ.get("SERVER_HOST", "127.0.0.1").strip()
    if not host or any(char.isspace() for char in host):
        raise ValueError("SERVER_HOST must be a non-empty address")
    port = environ.get("SERVER_PORT", "15002").strip()
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("SERVER_PORT must be an integer between 1 and 65535")
    return host, int(port)


def resolve_api_prefix(environ: Mapping[str, str]) -> str:
    prefix = environ.get("AGENT_API_PREFIX", "/api").strip()
    if not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)+", prefix):
        raise ValueError("AGENT_API_PREFIX must be an absolute path with non-empty segments")
    return prefix
