"""Package runtime sources and resources without tests or machine-specific runtime state."""

import argparse
import gzip
import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.framework.config.environment import ENVIRONMENTS, read_example
from scripts.template import project_identity

ENTRIES = ("install", "verify", "build", "start", "stop", "restart", "clean")
REQUIRED_FILES = (
    "template.json", "pyproject.toml", "uv.lock", "uv.toml", ".python-version", ".gitignore", "AGENTS.md",
    "scripts/template.py", "scripts/build_artifact.py", "scripts/common.sh", "scripts/listener.py",
    "windows/common.ps1", "windows/project.ps1", "windows/worker.ps1", "windows/process-job.cs", "windows/README.md",
    *(f"{entry}.sh" for entry in ENTRIES),
    *(f"windows/{entry}.ps1" for entry in ENTRIES),
)
OPTIONAL_FILES = ("application.json", "scripts/release.py", "scripts/package_skill.py", "scripts/package_sources.py")


def require_plain(path: Path):
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Linked paths are not supported: {path}")


def sources(directory: Path):
    require_plain(directory)
    for path in directory.iterdir():
        if path.name.startswith(".") or path.name in {"tests", "dist", "__pycache__"}:
            continue
        require_plain(path)
        if path.is_dir():
            yield from sources(path)
        elif path.suffix in {".py", ".md", ".json", ".yaml", ".yml", ".txt", ".sql", ".html"}:
            yield path


def release_files(root: Path) -> dict[str, bytes]:
    for directory in ("scripts", "windows"):
        require_plain(root / directory)
    paths = [root / name for name in REQUIRED_FILES]
    paths.extend(root / name for name in OPTIONAL_FILES if (root / name).exists())
    read_example(root)
    paths.append(root / ".env.example")
    paths.extend(sources(root / "app"))
    files = {}
    for path in paths:
        require_plain(path)
        name = path.relative_to(root).as_posix()
        if not path.is_file() or any(char in name for char in "\r\n\\"):
            raise ValueError(f"Invalid release path: {name!r}")
        data = path.read_bytes()
        if path.suffix == ".sh":
            data = data.replace(b"\r\n", b"\n")
        files[name] = data
    return files


def write_archive(staged: Path, release_name: str, files: dict[str, bytes]):
    with (
        staged.open("wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as bundle,
    ):
        for path, data in sorted(files.items()):
            member = tarfile.TarInfo(f"{release_name}/{path}")
            member.size = len(data)
            member.mode = 0o755 if path.endswith(".sh") else 0o644
            bundle.addfile(member, io.BytesIO(data))


def check_lock(root: Path):
    venv = root / (".venv-windows" if os.name == "nt" else ".venv")
    subprocess.run(["uv", "lock", "--check", "--offline", "--no-python-downloads"], cwd=root,
                   env=os.environ | {"UV_PROJECT_ENVIRONMENT": str(venv)}, check=True)


def build_artifact(root: Path, environment: str) -> Path:
    files = release_files(root)
    name, version = project_identity(root)
    check_lock(root)
    release_name = f"{name}-{version}"
    files["BUILD_ENV"] = f"{environment}\n".encode()
    files["MANIFEST.sha256"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {path}\n" for path, data in sorted(files.items())
    ).encode()
    output = root / "dist"
    require_plain(output)
    output.mkdir(exist_ok=True)
    archive = output / f"{release_name}-{environment}.tar.gz"
    # Temporary output is only promoted after all members have been written successfully.
    with tempfile.TemporaryDirectory(prefix=".build-", dir=output) as temporary:
        staged = Path(temporary) / archive.name
        write_archive(staged, release_name, files)
        checksum = Path(temporary) / f"{archive.name}.sha256"
        checksum.write_text(
            f"{hashlib.sha256(staged.read_bytes()).hexdigest()}  {archive.name}\n",
            encoding="utf-8", newline="\n",
        )
        staged.replace(archive)
        checksum.replace(output / checksum.name)
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=ENVIRONMENTS)
    try:
        print(build_artifact(ROOT, parser.parse_args().environment))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
