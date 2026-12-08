"""Initialize an independent application and adopt tagged upstream changes."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def git(*args):
    return run("git", *args, stdout=subprocess.PIPE).stdout.decode().strip()


def version(value):
    if not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", value):
        raise ValueError(f"Expected X.Y.Z, got {value!r}")
    return value


def tag_version(tag):
    if not tag.startswith("v"):
        raise ValueError("Expected tag vX.Y.Z")
    return version(tag[1:])


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, data, *, create=False):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temp = Path(output.name)
    try:
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if create:
            os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def fetch_release(repo, number):
    # Fetch explicitly so the business repository keeps its own vX.Y.Z tags.
    ref = "refs/template-tags/v" + version(number)
    git("fetch", "--no-tags", "--", repo, f"refs/tags/v{number}:{ref}")
    commit = git("rev-parse", ref + "^{commit}")
    if json.loads(git("show", commit + ":template.json")) != {"repository": repo, "version": number}:
        raise ValueError("Template declaration and requested release disagree")
    return commit


def initialize(name, number):
    if Path("application.json").exists():
        raise ValueError("Application is already initialized")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Application name must use lowercase words separated by hyphens")
    version(number)
    source = read("template.json")
    commit = fetch_release(source["repository"], source["version"])
    roots = git("rev-list", "--max-parents=0", "HEAD").splitlines()
    if len(roots) != 1 or git("rev-parse", roots[0] + "^{tree}") != git("rev-parse", commit + "^{tree}"):
        raise ValueError("Initial application tree does not match the declared template tag")
    baseline = {"version": source["version"], "commit": commit}
    save("application.json", {"name": name, "version": number, "template": source["repository"],
                              "created_from": baseline, "baseline": baseline}, create=True)


def upgrade(tag, pending):
    number = tag_version(tag)
    app = read("application.json")
    branch = git("branch", "--show-current")
    if pending.exists() or git("status", "--porcelain") or branch in ("", "main", "stable"):
        raise ValueError("Start on a clean upgrade branch with no pending upgrade")
    old = app["baseline"]
    if tuple(map(int, number.split("."))) <= tuple(map(int, old["version"].split("."))):
        raise ValueError("Choose a newer template release")
    base = fetch_release(app["template"], old["version"])
    if base != old["commit"]:
        raise ValueError("Recorded baseline and upstream tag disagree")
    target = fetch_release(app["template"], number)
    git("merge-base", "--is-ancestor", base, target)
    paths = git("diff", "--name-only", "-z", "--no-renames", base, target).rstrip("\0").split("\0")
    for path in paths:
        if path == "application.json" or (Path(path).name.startswith(".env") and path != ".env.example"):
            raise ValueError(f"Template release touches protected path {path}")
        if Path(path).exists() and not git("ls-files", "--", path):
            raise ValueError(f"Local file blocks template change: {path}")
    start = git("rev-parse", "HEAD")
    # Explicit merge base permits a three-way merge across unrelated histories.
    # Keep upstream commits out of the business branch's own history.
    state = {"branch": branch, "start": start, "from": base,
             "target": {"version": number, "commit": target}}
    save(pending, state, create=True)
    result = subprocess.run(["git", "merge-recursive", base, "--", start, target])
    if result.returncode and not (result.returncode == 1 and git("ls-files", "-u")):
        pending.unlink()
        raise ValueError("Merge failed; inspect working tree before retrying")
    if result.returncode:
        raise ValueError("Resolve conflicts, stage resolutions, validate and run finish")
    print("Review the changes, validate and run finish.")


def finish(pending):
    state = read(pending)
    app = read("application.json")
    if (git("branch", "--show-current") != state["branch"] or git("rev-parse", "HEAD") != state["start"]
            or app["baseline"]["commit"] != state["from"] or git("ls-files", "-u")):
        raise ValueError("Return to the original upgrade branch and resolve conflicts before committing")
    target = state["target"]
    if read("template.json") != {"repository": app["template"], "version": target["version"]}:
        raise ValueError("Working template declaration does not match upgrade target")
    app["baseline"] = target
    save("application.json", app)
    git("add", "--", "application.json")
    pending.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("name")
    init.add_argument("version")
    commands.add_parser("upgrade").add_argument("tag")
    commands.add_parser("finish")
    args = parser.parse_args()
    os.chdir(git("rev-parse", "--show-toplevel"))
    pending = Path(git("rev-parse", "--git-path", "template-upgrade.json"))
    if args.command == "init":
        initialize(args.name, args.version)
    elif args.command == "upgrade":
        upgrade(args.tag, pending)
    else:
        finish(pending)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
