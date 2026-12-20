"""Resolve the Python package index for the backend image and Skill packaging."""
import os
from pathlib import Path
from urllib.parse import urlsplit


INDEX = "PIP_INDEX_URL"


def package_sources(root, defaults=None):
    values = dict(defaults or {})
    path = root / "build.env"
    if path.exists():
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if key != INDEX or not sep:
                raise ValueError(f"{path.name}:{number}: expected {INDEX}=URL")
            values[key] = value.strip()

    address = os.environ.get(INDEX) or values.get(INDEX)
    if address is None:
        return {}
    parsed = urlsplit(address)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or any(c.isspace() for c in address)):
        raise ValueError(f"{INDEX} must be a credential-free HTTP(S) package index URL")
    return {INDEX: address}


def configured_sources(root):
    import tomllib

    with (root / "uv.toml").open("rb") as config:
        index = next(item["url"] for item in tomllib.load(config)["index"] if item.get("default"))
    return package_sources(root, {INDEX: index})


if __name__ == "__main__":
    Path(INDEX).write_text(configured_sources(Path.cwd())[INDEX], encoding="utf-8")
