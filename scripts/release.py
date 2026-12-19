"""Publish a template release or deliver a tagged pair of application images."""
import argparse
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from package_sources import package_sources
from template import git, read, run, tag_version


def template_release(tag, revision):
    number = tag_version(tag)
    git("fetch", "--no-tags", "origin", "refs/heads/main")
    main = git("rev-parse", "FETCH_HEAD")
    commit = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
    git("merge-base", "--is-ancestor", commit, main)
    source = json.loads(git("show", commit + ":template.json"))
    repo = source["repository"].removeprefix("https://github.com/").removesuffix(".git")
    origins = (f"https://github.com/{repo}", f"git@github.com:{repo}",
               f"ssh://git@github.com/{repo}", f"ssh://git@github.com:22/{repo}")
    origin = git("config", "--get", "remote.origin.url").removesuffix(".git")
    if origin not in origins or source["version"] != number:
        raise ValueError("Selected source, version and origin must match the release")
    note = git("show", f"{commit}:docs/releases/notes/{tag}.md")
    git("cat-file", "-e", commit + ":docs/feature-catalog.md")
    if not note:
        raise ValueError("Release note is empty")
    stable = git("ls-remote", "--heads", "origin", "refs/heads/stable")
    if stable:
        git("fetch", "--no-tags", "origin", "refs/heads/stable")
        git("merge-base", "--is-ancestor", "FETCH_HEAD", commit)
        previous = json.loads(git("show", "FETCH_HEAD:template.json"))["version"]
        if previous != number and tuple(map(int, previous.split("."))) >= tuple(map(int, number.split("."))):
            raise ValueError("Release version must advance stable")
    ref = f"refs/tags/{tag}"
    if git("ls-remote", "--refs", "origin", ref):
        git("fetch", "--no-tags", "origin", ref)
        if git("rev-parse", "FETCH_HEAD^{commit}") != commit:
            raise ValueError("Published tag points to another commit")
    else:
        git("push", "origin", f"{commit}:{ref}")

    body = note + f"\n\n[已有功能清单](https://github.com/{repo}/blob/{tag}/docs/feature-catalog.md)\n"
    view = subprocess.run(["gh", "release", "view", tag, "--repo", repo, "--json", "body,isDraft,isPrerelease"],
                          capture_output=True, encoding="utf-8")
    if view.returncode:
        if not any(s in view.stderr.lower() for s in ("release not found", "http 404")):
            raise ValueError(view.stderr.strip())
        run("gh", "release", "create", tag, "--repo", repo, "--verify-tag", "--title", tag,
            "--notes-file", "-", input=body.encode())
    else:
        release = json.loads(view.stdout)
        if release["isDraft"] or release["isPrerelease"] or release["body"].replace("\r\n", "\n").strip() != body.strip():
            raise ValueError("Existing GitHub Release differs from approved notes or release type")
    git("push", "origin", f"{commit}:refs/heads/stable")
    default = run("gh", "repo", "view", repo, "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name",
                  capture_output=True, text=True).stdout.strip()
    if default != "stable":
        run("gh", "repo", "edit", repo, "--default-branch", "stable")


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


def export_images(images, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
        temporary = Path(output.name)
    try:
        with subprocess.Popen(docker("save", *images), stdout=subprocess.PIPE) as process:
            with gzip.open(temporary, "wb", compresslevel=1) as packed:
                shutil.copyfileobj(process.stdout, packed)
            if process.wait():
                raise ValueError("Docker image export failed")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_image(image, role, commit, labels, remote):
    labels = {**labels, "io.agentos.image.role": role}
    exists = run(*docker("image", "ls", "-q", image), capture_output=True, text=True).stdout.strip()
    if not exists and remote:
        run(*docker("pull", image))
    elif not exists:
        flags = [arg for k, v in labels.items() for arg in ("--label", f"{k}={v}")]
        for key, address in package_sources(Path.cwd()).items():
            flags.extend(["--build-arg", f"{key}={address}"])
        # Only the tagged tree can enter the build, including on a dirty host with ignored files.
        with subprocess.Popen(["git", "archive", "--format=tar", commit], stdout=subprocess.PIPE) as archive:
            run(*docker("build", "--target", role, "--provenance=false", *flags, "-t", image, "-"),
                stdin=archive.stdout)
            if archive.wait():
                raise ValueError("Could not read tagged source")
    details = json.loads(run(*docker("image", "inspect", image), capture_output=True).stdout)[0]
    actual = details["Config"].get("Labels") or {}
    if any(actual.get(k) != v for k, v in labels.items()) or (remote and not matches_remote(details, remote)):
        raise ValueError(f"Existing image conflicts with the requested release: {image}")
    return details


def application_release(args):
    number = tag_version(args.tag)
    commit = git("rev-parse", f"refs/tags/{args.tag}^{{commit}}")
    if git("status", "--porcelain") or git("rev-parse", "HEAD") != commit:
        raise ValueError("Check out the application tag with a clean working tree")
    app = read("application.json")
    source = read("template.json")
    if app["version"] != number or source != {"version": app["baseline"]["version"], "repository": app["template"]}:
        raise ValueError("Application tag, metadata and adopted template must agree")
    labels = {"org.opencontainers.image.version": number, "org.opencontainers.image.revision": commit,
              "org.opencontainers.image.title": app["name"], "io.agentos.template.source": app["template"],
              "io.agentos.template.version": app["baseline"]["version"],
              "io.agentos.template.revision": app["baseline"]["commit"]}
    images = {role: f"{args.registry.rstrip('/')}/{app['name']}-{role}:{number}"
              for role in ("frontend", "backend")}
    # Validate both roles before publishing either. Resume a partial push by
    # verifying the published role and pushing only the missing one.
    pending = {}
    for role, image in images.items():
        remote = inspect_remote(image) if args.push else None
        details = prepare_image(image, role, commit, labels, remote)
        if args.push and not remote:
            pending[image] = details
    for image, details in pending.items():
        run(*docker("push", image))
        published = inspect_remote(image)
        if not published or not matches_remote(details, published):
            raise ValueError(f"Registry does not identify the built image: {image}")
    if args.output:
        export_images(images.values(), Path(args.output) / f"{app['name']}-{number}.tar.gz")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    template = commands.add_parser("template")
    template.add_argument("tag")
    template.add_argument("--commit", required=True)
    application = commands.add_parser("app")
    application.add_argument("tag")
    application.add_argument("--registry", required=True)
    application.add_argument("--push", action="store_true")
    application.add_argument("--output", help="Directory for offline image archive")
    args = parser.parse_args()
    os.chdir(git("rev-parse", "--show-toplevel"))
    if args.command == "template":
        template_release(args.tag, args.commit)
    elif args.push or args.output:
        application_release(args)
    else:
        parser.error("Select --push and/or --output DIRECTORY")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
