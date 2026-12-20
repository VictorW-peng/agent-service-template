"""Inspect a staged Skill with the target backend Python."""
import csv
import io
import json
import ntpath
import os
import platform
import re
import subprocess
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def target():
    return {"system": platform.system(), "machine": platform.machine(),
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "abi": sysconfig.get_config_var("SOABI")}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


class _HeaderLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        return _unique(self.construct_pairs(node, deep=deep))


def valid_segment(name):
    return (isinstance(name, str) and bool(name) and not re.search(r'[\s<>:"/\\|?*\x00-\x1f]', name)
            and not name.endswith(".") and not ntpath.isreserved(name))


def skill_metadata(text):
    try:
        lines = text.splitlines()
        end = lines.index("---", 1)
        if lines[0] != "---" or not any(line.strip() for line in lines[end + 1:]):
            raise ValueError
        meta = yaml.load("\n".join(lines[1:end]), Loader=_HeaderLoader)
        name, description = meta["name"], meta["description"]
        if (not valid_segment(name)
                or not isinstance(description, str) or not description.strip()
                or len(description.strip().splitlines()) != 1):
            raise ValueError
        return name, description.strip()
    except (KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise ValueError("invalid SKILL.md front matter or body") from exc


def _read_object(path):
    return parse_object(path.read_text(encoding="utf-8-sig"))


def parse_object(text):
    data = json.loads(text, object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError("expected JSON object")
    json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
    return data


def script_validator(path):
    from jsonschema import Draft201909Validator, Draft202012Validator

    from ...tools.schema import checked_validator

    schema_path = path.with_suffix(".schema.json")
    schema = {"type": "object", "additionalProperties": False}
    if schema_path.exists():
        schema = _read_object(schema_path)
        if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
            raise ValueError("expected a closed object schema")
    validator = checked_validator(schema)
    # Older dialects ignore all siblings of $ref, including additionalProperties.
    if "$ref" in schema and not isinstance(validator, (Draft201909Validator, Draft202012Validator)):
        raise ValueError("root reference overrides the closed object schema")
    return validator


def _validate_scripts(folder):
    if not folder.exists():
        return
    if not folder.is_dir():
        raise ValueError("expected scripts directory")
    for path in folder.rglob("*"):
        if path.name.endswith(".schema.json"):
            if not path.with_name(path.name.removesuffix(".schema.json") + ".py").is_file():
                raise ValueError("schema has no script")
        if path.suffix == ".py":
            try:
                compile(path.read_bytes(), path.name, "exec")
                script_validator(path)
            except Exception as exc:
                raise ValueError("invalid Python script or parameter schema") from exc


def _requirements(root):
    path = root / "requirements.txt"
    if not path.exists():
        return []
    declarations = []
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        value = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        if not value or value.startswith("#"):
            continue
        try:
            requirement = Requirement(value)
            if requirement.url or requirement.name.lower().endswith((".whl", ".zip", ".tar.gz")):
                raise ValueError
        except ValueError:
            raise ValueError(f"invalid dependency in requirements.txt line {number}") from None
        declarations.append(value)
    return declarations


def _check_files(dist, vendor):
    # Distribution.files silently filters missing entries on Python 3.13.
    record = dist.read_text("RECORD")
    if not record:
        raise ValueError("missing wheel RECORD")
    for relative, _, size in csv.reader(io.StringIO(record), strict=True):
        path = Path(relative)
        # pip --target moves installed console entry points to vendor/bin.
        if path.parts[:3] == ("..", "..", "..") and path.parts[3:4] == ("bin",):
            path = Path(*path.parts[3:])
        if not path.parts or path.anchor or ".." in path.parts:
            raise ValueError("invalid wheel RECORD path")
        file = vendor / path
        if (not file.is_file() or not file.resolve().is_relative_to(vendor.resolve())
                or size and file.stat().st_size != int(size)):
            raise ValueError("missing or incomplete wheel file")


def _versions(root, declarations):
    vendor = root / "vendor"
    packages = {}
    for dist in metadata.distributions(path=[str(vendor)]):
        key = canonicalize_name(dist.name, validate=True)
        if key in packages or not dist.version:
            raise ValueError("ambiguous wheel metadata")
        _check_files(dist, vendor)
        packages[key] = dist

    pending = [(Requirement(value), "") for value in declarations]
    visited = set()
    while pending:
        req, extra = pending.pop()
        if req.marker and not req.marker.evaluate({"extra": extra}):
            continue
        key = canonicalize_name(req.name)
        dist = packages.get(key)
        if req.url or dist is None or not req.specifier.contains(dist.version, prereleases=True):
            raise ValueError("missing or incompatible private dependency")
        for selected in req.extras | {""}:
            if (key, selected) not in visited:
                visited.add((key, selected))
                pending.extend((Requirement(value), selected) for value in dist.requires or ())
    if packages.keys() != {name for name, _ in visited}:
        raise ValueError("unexpected private dependencies")
    return {key: dist.version for key, dist in packages.items()}


def _manifest(root, name, declarations):
    manifest = {"format": 1, "name": name, "target": target(), "requirements": declarations,
                "distributions": _versions(root, declarations)}
    if declarations:
        # Capture the installed tree independently of each wheel's mutable RECORD.
        vendor = root / "vendor"
        manifest["files"] = {path.relative_to(vendor).as_posix(): path.stat().st_size
                             for path in sorted(vendor.rglob("*")) if path.is_file()}
    return manifest


class IncompatibleTarget(ValueError):
    pass


def verify_package(root, name):
    """Check a snapshot before execution. Never look up global distributions."""
    try:
        declarations = _requirements(root)
        path = root / "skill-package.json"
        if not path.exists() and not declarations and not (root / "vendor").exists():
            return
        manifest = _read_object(path)
        if manifest.get("target") != target():
            raise IncompatibleTarget("incompatible Skill target, check image or rebuild package")
        if type(manifest.get("format")) is not int or manifest != _manifest(root, name, declarations):
            raise ValueError("Skill manifest mismatch, rebuild package")
    except (OSError, csv.Error, TypeError, KeyError, UnicodeError, AttributeError, RecursionError) as exc:
        raise ValueError("incomplete Skill package, rebuild package") from exc


def _install(root, declarations, index):
    probe = (
        "import json, pip, platform, sys, sysconfig; "
        "print(json.dumps([platform.system(), platform.machine(), "
        "f'{sys.version_info.major}.{sys.version_info.minor}', sysconfig.get_config_var('SOABI')]))"
    )
    python = ["python", "-I", "-B"]
    check = subprocess.run([*python, "-c", probe], capture_output=True)
    if check.returncode or json.loads(check.stdout) != list(target().values()):
        raise ValueError("base Python, ABI or pip does not match the backend image")
    vendor = root / "vendor"
    vendor.mkdir()
    command = [*python, str(Path(__file__).with_name("install_wheels.py")), index or "",
               "--isolated", "--disable-pip-version-check", "--no-cache-dir",
               "--no-input", "install", "--ignore-installed", "--only-binary=:all:", "--no-compile",
               "--target", str(vendor), *declarations]
    if subprocess.run(command, env={"PIP_CONFIG_FILE": "/dev/null", "PATH": os.environ["PATH"]},
                      capture_output=True).returncode:
        raise ValueError("dependency installation failed, check target wheels, approved source and dependency versions")


def prepare(root, index=None):
    environment = target()
    if environment["system"] != "Linux" or not environment["abi"]:
        raise ValueError("expected Linux backend with a known ABI")
    name, _ = skill_metadata((root / "SKILL.md").read_text(encoding="utf-8-sig"))
    _validate_scripts(root / "scripts")
    declarations = _requirements(root)
    if declarations:
        _install(root, declarations, index)
    manifest = _manifest(root, name, declarations)
    (root / "skill-package.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        prepare(Path(sys.argv[1]), *sys.argv[2:])
    except ValueError as exc:
        sys.exit(str(exc))
    except OSError:
        sys.exit("cannot read Skill files or locate base Python")
    except Exception:
        sys.exit("target validation failed, check backend image and wheel metadata")
