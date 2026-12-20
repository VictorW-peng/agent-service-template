"""Build a new offline Skill directory using a locally available backend image."""
import argparse
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from package_sources import configured_sources

ROOT = Path(__file__).resolve().parents[1]


EXCLUDED = {"vendor", "skill-package.json", "venv", "__pycache__", "node_modules",
            "credentials", "credentials.json", "secrets", "secrets.json", "id_rsa", "id_ed25519"}


def check_entry(entry):
    info = entry.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1))):
        raise ValueError("unsafe link or special file")


def exclusions(directory, names):
    skipped = []
    for name in names:
        entry = Path(directory, name)
        check_entry(entry)
        key = name.casefold()
        if (key.startswith(".") or key in EXCLUDED
                or key.endswith((".pyc", ".pyo", ".env", ".key", ".pem", ".p12", ".pfx"))
                or entry.is_dir() and (entry / "pyvenv.cfg").exists()):
            skipped.append(name)
    return skipped


def prepare_in_image(stage, args):
    requirements = stage / "requirements.txt"
    online = not args.wheelhouse and requirements.is_file() and any(
        line.strip() and not line.lstrip().startswith("#")
        for line in requirements.read_text(encoding="utf-8-sig").splitlines())
    command = ["docker", "run", "--rm", "--pull", "never",
               "--mount", f"type=bind,src={stage},dst=/skill"]
    if not online:
        command.extend(["--network", "none"])
    if os.name == "posix":
        command.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
    if args.wheelhouse:
        check_entry(args.wheelhouse)
        wheels = args.wheelhouse.resolve(strict=True)
        if "," in str(wheels):
            raise ValueError("wheelhouse path cannot contain a comma")
        for item in wheels.iterdir():
            check_entry(item)
            if not item.is_file() or item.suffix != ".whl":
                raise ValueError("expected a dedicated wheelhouse")
        command.extend(["--mount", f"type=bind,src={wheels},dst=/wheels,readonly"])
    command.extend(["--entrypoint", ".venv/bin/python", args.image, "-B",
                    "-m", "app.framework.agentscope.skills.package", "/skill"])
    if online:
        command.append(configured_sources(ROOT, ROOT / "backend/uv.toml")["PIP_INDEX_URL"])
    if subprocess.run(command).returncode or not (stage / "skill-package.json").is_file():
        raise ValueError("target validation failed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--wheelhouse", type=Path)
    args = parser.parse_args(argv)
    if not args.image or args.image.startswith("-"):
        raise ValueError("expected a local backend image name")
    check_entry(args.source)
    source = args.source.resolve(strict=True)
    if not (source / "SKILL.md").is_file():
        raise ValueError("source must contain SKILL.md")
    if args.output.exists() or args.output.is_symlink():
        raise ValueError("output already exists")
    output = args.output.resolve()
    if "," in str(output.parent):
        raise ValueError("output parent path cannot contain a comma")
    if source.is_relative_to(output) or output.is_relative_to(source):
        raise ValueError("source and output overlap")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "skill"
        shutil.copytree(source, stage, ignore=exclusions, copy_function=shutil.copyfile)
        prepare_in_image(stage, args)
        if output.exists() or output.is_symlink():
            raise ValueError("output already exists")
        stage.rename(output)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"Skill packaging failed: {error}")
