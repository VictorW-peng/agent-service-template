"""Read service identity without loading runtime configuration or template tooling."""
import argparse
import json
import re
from pathlib import Path


def read(path):
    if path.is_symlink():
        raise ValueError
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError
    return data


def identity(root, production):
    manifest = root / "application.json"
    if manifest.exists():
        app = read(manifest)
    else:
        app = {"name": "agent-service-template-backend", "version": read(root / "template.json")["version"]}
    name, version = app["name"], app["version"]
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError
    if not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", version):
        raise ValueError
    # A Git checkout has no release.json. A published archive must match its release metadata.
    release = root / "release.json"
    if production and release.exists():
        record = read(release)
        if any(record[key] != app[key] for key in ("name", "version", "baseline")):
            raise ValueError
        for item in (record, record["baseline"]):
            if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", item["commit"]):
                raise ValueError
    return name, version


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--production", action="store_true")
    args = parser.parse_args()
    try:
        name, version = identity(Path(__file__).resolve().parents[1], args.production)
    except (KeyError, ValueError, TypeError, OSError):
        parser.error("check application.json, template.json and release.json for invalid or mismatched identity")
    print(f"{name} {version}" if args.production else name)
