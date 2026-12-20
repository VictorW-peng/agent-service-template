"""Read optional package registry overrides for image builds."""
import os
from pathlib import Path
from urllib.parse import urlsplit


KEYS = ("PIP_INDEX_URL", "NPM_CONFIG_REGISTRY")


def package_sources(root, defaults=None):
    values = dict(defaults or {})
    path = root / "build.env"
    if path.exists():
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if key not in KEYS or not sep:
                raise ValueError(f"{path.name}:{number}: expected KEY=URL for {' or '.join(KEYS)}")
            values[key] = value.strip()

    for key in KEYS:
        address = os.environ.get(key) or values.get(key)
        if address is None:
            continue
        parsed = urlsplit(address)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.query or parsed.fragment or any(c.isspace() for c in address)):
            raise ValueError(f"{key} must be a credential-free HTTP(S) package index URL")
        values[key] = address
    return values


def configured_sources(root, config_path):
    import tomllib

    with config_path.open("rb") as config:
        index = next(item["url"] for item in tomllib.load(config)["index"] if item.get("default"))
    return package_sources(root, {"PIP_INDEX_URL": index})


if __name__ == "__main__":
    sources = configured_sources(Path.cwd(), Path("uv.toml"))
    for key in KEYS:
        Path(key).write_text(sources.get(key, ""), encoding="utf-8")
