"""Deliver a tagged backend image or Linux source archive."""
import argparse
import filecmp
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from package_sources import package_sources
from template import application_name, tag_version, validate_path, version

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_PATHS = (
    "app", ":(exclude,glob)app/framework/db/protocol_v1/**",
    *(":(exclude,glob,icase)app/**/" + pattern for pattern in ("build.env", "*.key", "*.pem", "first-admin.json")),
    ":(exclude,glob)app/**/.*", ":(exclude,glob)app/**/.*/**",
    ":(exclude,glob)app/**/__pycache__/**", ":(exclude,glob)app/**/tests/**",
    ":(exclude,glob)app/**/dist/**", ":(exclude,glob)app/**/*.py[co]",
)


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def git(*args):
    return run("git", "-C", ROOT, *args, stdout=subprocess.PIPE).stdout.decode().strip()


def docker(*args):
    if os.environ.get("AGENT_DOCKER_WSL") == "1":
        return ["wsl.exe", "--exec", "docker", *args]
    return ["docker", *args]


def inspect_remote(image):
    result = subprocess.run(docker("buildx", "imagetools", "inspect", "--raw", image), capture_output=True)
    if result.returncode:
        detail = result.stderr.decode(errors="replace").lower()
        if any(s in detail for s in ("manifest unknown", "name unknown", f"{image.lower()}: not found")):
            return None
        raise ValueError(detail.strip())
    manifest = json.loads(result.stdout)
    if "config" not in manifest:
        raise ValueError("Existing tag is not a single-platform release manifest")
    return {"manifest": "sha256:" + hashlib.sha256(result.stdout).hexdigest(),
            "config": manifest["config"]["digest"]}


def matches_remote(details, remote):
    # The containerd store exposes a manifest descriptor; the classic store exposes a config ID.
    descriptor = details.get("Descriptor")
    return (descriptor["digest"] == remote["manifest"] if descriptor else details["Id"] == remote["config"])


def publish_archive(staged, destination):
    try:
        os.link(staged, destination)
    except FileExistsError:
        if destination.is_symlink() or not filecmp.cmp(staged, destination, shallow=False):
            raise ValueError(f"Existing archive conflicts with the requested release: {destination}") from None


def export_image(image, destination):
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / destination.name
        with subprocess.Popen(docker("save", image), stdout=subprocess.PIPE) as process:
            with gzip.GzipFile(staged, "wb", compresslevel=1, mtime=0) as packed:
                shutil.copyfileobj(process.stdout, packed)
            if process.wait():
                raise ValueError("Docker image export failed")
        publish_archive(staged, destination)


def prepare_image(image, tree, labels, remote):
    exists = run(*docker("image", "ls", "-q", image), capture_output=True, text=True).stdout.strip()
    if not exists and remote:
        run(*docker("pull", image))
    elif not exists:
        flags = [arg for k, v in labels.items() for arg in ("--label", f"{k}={v}")]
        for key, address in package_sources(ROOT).items():
            flags.extend(["--build-arg", f"{key}={address}"])
        # Limit even the tar sent to Docker, independently of the Dockerfile's COPY rules.
        repo = git("rev-parse", "--show-toplevel")
        context = ("Dockerfile", ".dockerignore", "build.env.example", "scripts/package_sources.py",
                   "application.json", "template.json", "startup.json", "pyproject.toml", "uv.lock", "uv.toml", *RUNTIME_PATHS)
        with subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", tree, "--",
                               *context],
                              stdout=subprocess.PIPE) as archive:
            run(*docker("build", "--target", "backend", "--provenance=false", *flags, "-t", image, "-"),
                stdin=archive.stdout)
            archive.stdout.read()
            if archive.wait():
                raise ValueError("Could not read tagged source")
    details = json.loads(run(*docker("image", "inspect", image), capture_output=True).stdout)[0]
    actual = details["Config"].get("Labels") or {}
    if any(actual.get(k) != v for k, v in labels.items()) or (remote and not matches_remote(details, remote)):
        raise ValueError(f"Existing image conflicts with the requested release: {image}")
    return details


def tagged_files(tree, required, *, include_app=False):
    files = {}
    repo = git("rev-parse", "--show-toplevel")
    paths = (*required, *RUNTIME_PATHS) if include_app else required
    with subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", tree, "--",
                           *paths], stdout=subprocess.PIPE) as archive:
        with tarfile.open(fileobj=archive.stdout, mode="r|") as bundle:
            for entry in bundle:
                if entry.isdir():
                    continue
                name = entry.name
                if name not in required and not (include_app and name.startswith("app/")):
                    continue
                validate_path(name)
                if not entry.isfile():
                    raise ValueError(f"Expected regular file: {name}")
                data = bundle.extractfile(entry).read()
                if name.endswith((".sh", ".service.in")) or name == "deploy/compose/compose.yaml":
                    data = data.replace(b"\r\n", b"\n")
                files[name] = data
        # tarfile stops at the first end marker. Drain Git's block padding before waiting.
        archive.stdout.read()
        if archive.wait():
            raise ValueError("Could not read tagged source")
    if include_app:
        required = (*required, "app/serve.py", "app/startup.py", "app/migrate.py", "app/bootstrap_admin.py",
                    "app/framework/config/startup_contract.py", "app/framework/config/startup.schema.json",
                    "app/framework/config/paths.py", "app/framework/db/protocol_v2/project-meta.sql",
                    "app/framework/db/protocol_v2/structure.json", "app/framework/db/protocol_v2/review.sql",
                    "app/framework/db/protocol_v2/README.md")
    for name in required:
        if not files.get(name, b"").strip():
            raise ValueError(f"Missing required release file: {name}")
    return files


def compose_files(tree, image, release, destination):
    required = ("deploy/compose/deploy.sh", "deploy/compose/compose.yaml",
                "deploy/compose/compose.file.yaml", "deploy/compose/compose.certificates.yaml",
                "deploy/compose/compose.admin.yaml", "compose.prepare.yaml")
    files = {Path(k).name: v for k, v in tagged_files(tree, required).items()}
    metadata = {"RELEASE_IMAGE": image, "RELEASE_NAME": release["name"], "RELEASE_VERSION": release["version"],
                "RELEASE_COMMIT": release["commit"], "BASELINE_VERSION": release["baseline"]["version"],
                "BASELINE_COMMIT": release["baseline"]["commit"]}
    files["release.env"] = "".join(f"{key}={value}\n" for key, value in metadata.items()).encode()
    if destination.exists() or destination.is_symlink():
        if (destination.is_symlink() or not destination.is_dir()
                or {p.name for p in destination.iterdir()} != files.keys()
                or any((destination / key).is_symlink() or not (destination / key).is_file()
                       or (destination / key).read_bytes() != data for key, data in files.items())):
            raise ValueError(f"Existing Compose directory conflicts with the requested release: {destination}")
        return {}
    return files


def export_compose(destination, files):
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / destination.name
        staged.mkdir()
        for key, data in files.items():
            (staged / key).write_bytes(data)
        (staged / "deploy.sh").chmod(0o755)
        staged.rename(destination)


def write_archive(staged, release_name, files):
    # Stable ordering and metadata let a repeated export reuse an identical archive.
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


def export_source(tree, release, output):
    sys.path.insert(0, str(ROOT))
    from app.framework.config.environment import read_example

    required = ("application.json", "template.json", "startup.json", ".python-version", "pyproject.toml",
                "uv.lock", "uv.toml", ".env.example", "service.sh", "scripts/linux/service.sh",
                "scripts/linux/project.sh", "scripts/listener.py", "scripts/service_identity.py",
                "deploy/source/agent.service.in")
    files = tagged_files(tree, required, include_app=True)
    files["release.json"] = (json.dumps(release, indent=2) + "\n").encode()
    release_name = f"{release['name']}-{release['version']}"
    output.mkdir(parents=True, exist_ok=True)
    destination = output / f"{release_name}-source.tar.gz"
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        root = Path(temporary)
        for path in ("startup.json", ".env.example", ".python-version", "pyproject.toml", "uv.lock", "uv.toml"):
            (root / path).write_bytes(files[path])
        read_example(root)
        try:
            run("uv", "lock", "--check", "--offline", "--no-python-downloads", cwd=root,
                env=os.environ | {"UV_PROJECT_ENVIRONMENT": str(root / ".venv")})
        except subprocess.CalledProcessError:
            raise ValueError("Check uv.lock and pyproject.toml for the tagged release") from None
        staged = root / destination.name
        write_archive(staged, release_name, files)
        publish_archive(staged, destination)
    print(destination)


def tagged_application(tag):
    number = tag_version(tag.rsplit("/", 1)[-1])
    ref = f"refs/tags/{tag}"
    git("check-ref-format", ref)
    commit = git("rev-parse", "--verify", f"{ref}^{{commit}}")
    if git("status", "--porcelain", "--untracked-files=normal") or git("rev-parse", "HEAD") != commit:
        raise ValueError("Check out the application tag with a clean working tree")
    mount = git("rev-parse", "--show-prefix").rstrip("/") or "."
    tree = git("rev-parse", "--verify", f"{commit}:" + ("" if mount == "." else mount))
    app = json.loads(git("cat-file", "blob", f"{tree}:application.json"))
    source = json.loads(git("cat-file", "blob", f"{tree}:template.json"))
    if not isinstance(app, dict):
        raise ValueError("Expected an object in application.json")
    application_name(app.get("name"))
    if app.get("backend_dir") != mount:
        raise ValueError("Invalid backend directory")
    baseline = app.get("baseline")
    if (not isinstance(baseline, dict) or not isinstance(baseline.get("commit"), str)
            or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", baseline["commit"])):
        raise ValueError("Expected a full template baseline commit in application.json")
    repository = app.get("template")
    if (not isinstance(repository, str) or not repository.strip() or app.get("version") != number
            or source != {"version": version(baseline.get("version")), "repository": repository}):
        raise ValueError("Application tag, metadata and adopted template must agree")
    return tree, commit, app


def application_release(args):
    tree, commit, app = tagged_application(args.tag)
    name, number = app["name"], app["version"]
    release = {"name": name, "version": number, "commit": commit, "baseline": app["baseline"]}
    if args.artifact == "source":
        return export_source(tree, release, Path(args.output))
    labels = {"io.agentos.image.role": "backend",
              "org.opencontainers.image.version": number, "org.opencontainers.image.revision": commit,
              "org.opencontainers.image.title": name, "io.agentos.template.source": app["template"],
              "io.agentos.template.version": app["baseline"]["version"],
              "io.agentos.template.revision": app["baseline"]["commit"]}
    image = f"{args.registry.rstrip('/')}/{name}:{number}"
    if not re.fullmatch(r"[a-z0-9][a-z0-9._:/-]+", image):
        raise ValueError("Expected a registry and repository prefix without credentials")
    output = Path(args.output) if args.output else ROOT / "dist"
    compose = output / f"{name}-{number}-compose"
    files = compose_files(tree, image, release, compose)
    remote = inspect_remote(image) if args.push else None
    details = prepare_image(image, tree, labels, remote)
    output.mkdir(parents=True, exist_ok=True)
    if args.output:
        export_image(image, output / f"{name}-{number}.tar.gz")
    if files:
        export_compose(compose, files)
    if args.push and not remote:
        run(*docker("push", image))
        published = inspect_remote(image)
        if not published or not matches_remote(details, published):
            raise ValueError(f"Registry does not identify the built image: {image}")
    print(compose)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("--artifact", choices=("source", "image"), default="image")
    parser.add_argument("--registry")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--output", help="Directory for source or offline image archive")
    args = parser.parse_args()
    if args.artifact == "source":
        if not args.output or args.registry is not None or args.push:
            parser.error("Source release requires --output DIRECTORY without --registry or --push")
    elif not args.registry or not (args.push or args.output):
        parser.error("Image release requires --registry and --push and/or --output DIRECTORY")
    application_release(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, tarfile.TarError) as error:
        sys.exit(str(error))
