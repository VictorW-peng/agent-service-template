"""Deliver one tagged backend image."""
import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from package_sources import package_sources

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
        # Only the tagged tree can enter the build, including on a dirty host with ignored files.
        repo = git("rev-parse", "--show-toplevel")
        with subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", tree],
                              stdout=subprocess.PIPE) as archive:
            run(*docker("build", "--target", "backend", "--provenance=false", *flags, "-t", image, "-"),
                stdin=archive.stdout)
            if archive.wait():
                raise ValueError("Could not read tagged source")
    details = json.loads(run(*docker("image", "inspect", image), capture_output=True).stdout)[0]
    actual = details["Config"].get("Labels") or {}
    if any(actual.get(k) != v for k, v in labels.items()) or (remote and not matches_remote(details, remote)):
        raise ValueError(f"Existing image conflicts with the requested release: {image}")
    return details


def application_release(args):
    tag = args.tag.rsplit("/", 1)[-1]
    if not re.fullmatch(r"v(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", tag):
        raise ValueError("Expected tag vX.Y.Z or <prefix>/vX.Y.Z")
    number = tag[1:]
    ref = f"refs/tags/{args.tag}"
    git("check-ref-format", ref)
    commit = git("rev-parse", "--verify", f"{ref}^{{commit}}")
    if git("status", "--porcelain") or git("rev-parse", "HEAD") != commit:
        raise ValueError("Check out the application tag with a clean working tree")
    mount = git("rev-parse", "--show-prefix").rstrip("/") or "."
    tree = commit if mount == "." else f"{commit}:{mount}"
    app = json.loads((ROOT / "application.json").read_text(encoding="utf-8"))
    source = json.loads((ROOT / "template.json").read_text(encoding="utf-8"))
    if app["backend_dir"] != mount or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", app["name"]):
        raise ValueError("Invalid application name or backend directory")
    if app["version"] != number or source != {"version": app["baseline"]["version"], "repository": app["template"]}:
        raise ValueError("Application tag, metadata and adopted template must agree")
    labels = {"io.agentos.image.role": "backend",
              "org.opencontainers.image.version": number, "org.opencontainers.image.revision": commit,
              "org.opencontainers.image.title": app["name"], "io.agentos.template.source": app["template"],
              "io.agentos.template.version": app["baseline"]["version"],
              "io.agentos.template.revision": app["baseline"]["commit"]}
    image = f"{args.registry.rstrip('/')}/{app['name']}:{number}"
    remote = inspect_remote(image) if args.push else None
    details = prepare_image(image, tree, labels, remote)
    if args.push and not remote:
        run(*docker("push", image))
        published = inspect_remote(image)
        if not published or not matches_remote(details, published):
            raise ValueError(f"Registry does not identify the built image: {image}")
    if args.output:
        export_image(image, Path(args.output) / f"{app['name']}-{number}.tar.gz")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("--registry", required=True)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--output", help="Directory for offline image archive")
    args = parser.parse_args()
    if not (args.push or args.output):
        parser.error("Select --push and/or --output DIRECTORY")
    application_release(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
