"""Deliver a tagged backend image or Linux source archive."""
import argparse
import filecmp
import gzip
import hashlib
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


def export_image(image, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
        temporary = Path(output.name)
    try:
        with subprocess.Popen(docker("save", image), stdout=subprocess.PIPE) as process:
            with gzip.open(temporary, "wb", compresslevel=1) as packed:
                shutil.copyfileobj(process.stdout, packed)
            if process.wait():
                raise ValueError("Docker image export failed")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_image(image, tree, labels, remote):
    exists = run(*docker("image", "ls", "-q", image), capture_output=True, text=True).stdout.strip()
    if not exists and remote:
        run(*docker("pull", image))
    elif not exists:
        flags = [arg for k, v in labels.items() for arg in ("--label", f"{k}={v}")]
        for key, address in package_sources(ROOT).items():
            flags.extend(["--build-arg", f"{key}={address}"])
        # Exclude runtime configuration before streaming the tar, even if it was committed.
        repo = git("rev-parse", "--show-toplevel")
        with subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", tree, "--",
                               ":(exclude,glob)**/.env", ":(exclude,glob)**/.env.*"],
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


def runtime_path(name):
    return (name.startswith("app/") and not name.endswith((".pyc", ".pyo"))
            and not any(part.startswith(".") or part in {"tests", "dist", "__pycache__"}
                        for part in name.split("/")))


def source_files(tree):
    required = ("application.json", "template.json", ".python-version", "pyproject.toml",
                "uv.lock", "uv.toml", ".env.example", "deploy/source/deploy.sh",
                "deploy/source/agent.service.in")
    files = {}
    repo = git("rev-parse", "--show-toplevel")
    with subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", tree, "--",
                           *required, "app"], stdout=subprocess.PIPE) as archive:
        with tarfile.open(fileobj=archive.stdout, mode="r|") as bundle:
            for entry in bundle:
                if entry.isdir():
                    continue
                name = entry.name
                if name not in required and not runtime_path(name):
                    continue
                validate_path(name)
                if not entry.isfile():
                    raise ValueError(f"Expected regular file: {name}")
                data = bundle.extractfile(entry).read()
                if name.endswith((".sh", ".service.in")):
                    data = data.replace(b"\r\n", b"\n")
                files[name.removeprefix("deploy/source/")] = data
        # tarfile stops at the first end marker. Drain Git's block padding before waiting.
        archive.stdout.read()
        if archive.wait():
            raise ValueError("Could not read tagged source")
    for name in (*required, "app/serve.py"):
        if name.removeprefix("deploy/source/") not in files:
            raise ValueError(f"Missing required release file: {name}")
    return files


def export_source(tree, release, output):
    from build_artifact import check_lock, read_example, write_archive

    files = source_files(tree)
    files["release.json"] = (json.dumps(release, indent=2) + "\n").encode()
    release_name = f"{release['name']}-{release['version']}"
    output.mkdir(parents=True, exist_ok=True)
    destination = output / f"{release_name}-source.tar.gz"
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        root = Path(temporary)
        for path in (".env.example", ".python-version", "pyproject.toml", "uv.lock", "uv.toml"):
            (root / path).write_bytes(files[path])
        read_example(root)
        try:
            check_lock(root)
        except subprocess.CalledProcessError:
            raise ValueError("Check uv.lock and pyproject.toml for the tagged release") from None
        staged = root / destination.name
        write_archive(staged, release_name, files)
        try:
            os.link(staged, destination)
        except FileExistsError:
            if destination.is_symlink() or not filecmp.cmp(staged, destination, shallow=False):
                raise ValueError(f"Existing archive conflicts with the requested release: {destination}") from None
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
    if args.artifact == "source":
        release = {"name": name, "version": number, "commit": commit, "baseline": app["baseline"]}
        return export_source(tree, release, Path(args.output))
    labels = {"io.agentos.image.role": "backend",
              "org.opencontainers.image.version": number, "org.opencontainers.image.revision": commit,
              "org.opencontainers.image.title": name, "io.agentos.template.source": app["template"],
              "io.agentos.template.version": app["baseline"]["version"],
              "io.agentos.template.revision": app["baseline"]["commit"]}
    image = f"{args.registry.rstrip('/')}/{name}:{number}"
    remote = inspect_remote(image) if args.push else None
    details = prepare_image(image, tree, labels, remote)
    if args.push and not remote:
        run(*docker("push", image))
        published = inspect_remote(image)
        if not published or not matches_remote(details, published):
            raise ValueError(f"Registry does not identify the built image: {image}")
    if args.output:
        export_image(image, Path(args.output) / f"{name}-{number}.tar.gz")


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
