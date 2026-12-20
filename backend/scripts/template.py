"""Initialize an independent application and adopt tagged upstream changes."""
import argparse
import hashlib
import json
import stat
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


def project_identity(root: Path) -> tuple[str, str]:
    application = root / "application.json"
    manifest = application if application.exists() else root / "template.json"
    if manifest.is_symlink():
        raise ValueError(f"Expected a regular file: {manifest}")
    data = read(manifest)
    name = data.get("name") if manifest == application else "agent-service-template-backend"
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Application name must use lowercase words separated by hyphens")
    return name, version(data.get("version", ""))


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


BUSINESS = ("backend/app/business", "frontend/src/business", "frontend/public/business",
            "backend/tests/business", "frontend/tests/business")
BUSINESS_PREFIXES = tuple(root + "/" for root in BUSINESS)


def entries(commit):
    data = run("git", "ls-tree", "-rz", commit, stdout=subprocess.PIPE).stdout
    return {os.fsdecode(entry.split(b"\t", 1)[1]): entry for entry in data.split(b"\0") if entry}


def protected(path):
    return path.startswith(BUSINESS_PREFIXES)


def validate_tree(tree):
    for path in tree:
        folded = path.casefold()
        for root in BUSINESS:
            if (root + "/").startswith(folded + "/") or (
                    folded.startswith(root + "/") and not path.startswith(root + "/")):
                raise ValueError(f"Unsafe business path: {path}")


def business_snapshot():
    # Include ignored files, which Git's index and status do not cover.
    snapshot = {}

    def visit(item):
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode):
            content = os.readlink(item)
        elif getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Unsafe business path: {item}")
        elif stat.S_ISDIR(info.st_mode):
            for child in item.iterdir():
                visit(child)
            return
        elif stat.S_ISREG(info.st_mode):
            digest = hashlib.blake2b()
            with item.open("rb") as stream:
                for chunk in iter(lambda: stream.read(65536), b""):
                    digest.update(chunk)
            content = digest.digest()
        else:
            raise ValueError(f"Unsafe business path: {item}")
        snapshot[item.as_posix()] = (info.st_mode, content)

    for root in BUSINESS:
        parent = Path(".")
        for part in root.split("/"):
            names = [p.name for p in parent.iterdir() if p.name.casefold() == part]
            if not names:
                break
            parent /= part
            if (names != [part] or parent.is_symlink() or not parent.is_dir()
                    or getattr(parent.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError(f"Unsafe business path: {parent}")
        else:
            visit(parent)
    return snapshot


def check_local_path(path, tracked):
    item = Path(path)
    for parent in item.parents:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise ValueError(f"Local path blocks template change: {parent}")
    if path not in tracked and (item.exists() or item.is_symlink()):
        raise ValueError(f"Local path blocks template change: {path}")


def merge_input(shared, business):
    # Build a disposable tree without touching the application's index or history.
    with tempfile.TemporaryDirectory() as directory:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(directory) / "index"))
        records = [entry for path, entry in shared.items() if not protected(path)]
        records.extend(business.values())
        run("git", "update-index", "-z", "--index-info", env=env, input=b"\0".join(records) + b"\0")
        return run("git", "write-tree", env=env, stdout=subprocess.PIPE).stdout.decode().strip()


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
    start = git("rev-parse", "HEAD")
    current, previous, release = entries(start), entries(base), entries(target)
    for tree in (current, previous, release):
        validate_tree(tree)
    business = {path: entry for path, entry in current.items() if protected(path)}
    paths = sorted(path for path in previous.keys() | release.keys()
                   if previous.get(path) != release.get(path))
    print(f"Review extension changes and migration steps: git show {target}:docs/releases/notes/{tag}.md")
    for path in paths:
        if protected(path):
            status = "added" if path not in previous else "deleted" if path not in release else "modified"
            print(f"Excluded business sample ({status}): {path}")
            continue
        if path == "application.json" or (Path(path).name.startswith(".env") and path != ".env.example"):
            raise ValueError(f"Template release touches protected path {path}")
        check_local_path(path, current)
    snapshot = business_snapshot()
    old_tree = merge_input(previous, business)
    new_tree = merge_input(release, business)
    # Explicit merge base permits a three-way merge across unrelated histories.
    # Keep upstream commits out of the business branch's own history.
    state = {"branch": branch, "start": start, "from": old,
             "target": {"version": number, "commit": target}}
    save(pending, state, create=True)
    result = subprocess.run(["git", "merge-recursive", "--no-renames", old_tree, "--", start, new_tree])
    if snapshot != business_snapshot() or git("diff", "--cached", "--raw", start, "--", *BUSINESS):
        raise ValueError("Business files changed unexpectedly; inspect working tree before continuing")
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
            or app["baseline"] != state["from"] or git("ls-files", "-u")):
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
    commands.add_parser("project-name")
    args = parser.parse_args()
    if args.command == "project-name":
        print(project_identity(Path(__file__).resolve().parents[1])[0])
        return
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
