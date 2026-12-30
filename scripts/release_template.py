"""Publish a tagged template commit from main and advance stable."""
import argparse
import json
import re
import subprocess
import sys
from pathlib import PurePosixPath


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def git(*args):
    return run("git", *args, stdout=subprocess.PIPE).stdout.decode().strip()


def version(value):
    if not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", value):
        raise ValueError(f"Expected X.Y.Z, got {value!r}")
    return value


def version_tuple(value):
    return tuple(map(int, version(value).split(".")))


def tag_version(tag):
    if not tag.startswith("v"):
        raise ValueError("Expected tag vX.Y.Z")
    return version(tag[1:])


def template_release(tag, revision):
    number = tag_version(tag)
    git("fetch", "--no-tags", "origin", "refs/heads/main")
    main = git("rev-parse", "FETCH_HEAD")
    commit = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
    git("merge-base", "--is-ancestor", commit, main)
    for path in git("ls-tree", "-r", "-z", "--name-only", commit).split("\0"):
        if path in {"backend/.env.example", "test-host/.env.example"}:
            continue
        parts = PurePosixPath(path.casefold()).parts
        if any(p.startswith(".env") or p in {".runtime", ".startup", "build.env", "first-admin.json"}
               or p.endswith((".key", ".pem")) for p in parts):
            raise ValueError("Private configuration in selected tree")
    source = json.loads(git("show", commit + ":backend/template.json"))
    repo = source["repository"].removeprefix("https://github.com/").removesuffix(".git")
    origins = (f"https://github.com/{repo}", f"git@github.com:{repo}",
               f"ssh://git@github.com/{repo}", f"ssh://git@github.com:22/{repo}")
    origin = git("config", "--get", "remote.origin.url").removesuffix(".git")
    if origin not in origins or source["version"] != number:
        raise ValueError("Selected source, version and origin must match the release")
    note = git("show", f"{commit}:docs/releases/notes/{tag}.md")
    if not git("show", commit + ":docs/feature-catalog.md"):
        raise ValueError("Feature catalog is empty")
    if not note:
        raise ValueError("Release note is empty")
    stable = git("ls-remote", "--heads", "origin", "refs/heads/stable")
    if stable:
        git("fetch", "--no-tags", "origin", "refs/heads/stable")
        git("merge-base", "--is-ancestor", "FETCH_HEAD", commit)
        previous = json.loads(git("show", "FETCH_HEAD:backend/template.json"))["version"]
        if git("rev-parse", "FETCH_HEAD") != commit and version_tuple(previous) >= version_tuple(number):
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    template_release(args.tag, args.commit)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
