"""Initialize an independent application and adopt tagged upstream changes."""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def git(*args):
    return run("git", *args, stdout=subprocess.PIPE).stdout.decode().strip()


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", value):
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


def fetch_source(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("source must not be blank")
    path = Path(value)
    # A Windows drive prefix can also contain a colon before the first slash.
    if path.is_absolute() or (not path.drive and re.match(r"[^/\\]+:", value)):
        return value
    return str(path.resolve())


def fetch_release(repo, number, fetch_from):
    version(number)
    if number.startswith("0.1."):
        raise ValueError("Legacy v0.1.x whole-repository templates require manual migration")
    # Fetch explicitly so the business repository keeps its own vX.Y.Z tags.
    ref = "refs/template-tags/v" + number
    source = repo if fetch_from is None else fetch_from
    git("fetch", "--no-tags", "--", source, f"refs/tags/v{number}:{ref}")
    commit = git("rev-parse", ref + "^{commit}")
    if json.loads(git("show", commit + ":backend/template.json")) != {"repository": repo, "version": number}:
        raise ValueError("Template declaration and requested release disagree")
    return commit


def application_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Application name must use lowercase words separated by hyphens")
    return name


@dataclass(frozen=True)
class MountSpec:
    source_prefix: str
    target_dir: str
    protected_rel_paths: tuple[str, ...]

    def relative(self, path):
        prefix = self.path("")
        return path[len(prefix):] if path.startswith(prefix) else None

    def protected(self, relative):
        return (relative == "application.json" or self.private_environment(relative)
                or any(relative.startswith(p + "/") for p in self.protected_rel_paths))

    def private_environment(self, relative):
        if "/" in relative:
            return False
        name = relative.casefold()
        if self.source_prefix == "backend":
            return (name in {".startup", ".runtime", "build.env", "first-admin.json"} or
                    name.endswith((".key", ".pem")) or
                    name.startswith(".env") and relative != ".env.example")
        return name == ".env.private" or re.fullmatch(r"\.env\..*\.local", name) is not None

    def path(self, relative):
        return relative if self.target_dir == "." else f"{self.target_dir}/{relative}"


def validate_path(path):
    if not isinstance(path, str) or not path:
        raise ValueError(f"Invalid relative path: {path}")
    for part in path.split("/"):
        if (not part or part.endswith((".", " ")) or "\\" in part or ":" in part
                or part.casefold() in (".git", "git~1") or (os.name == "nt" and os.path.isreserved(part))):
            raise ValueError(f"Unsafe path: {path}")


def local_path(path):
    """Check spelling and links component by component before descending."""
    item = Path(".")
    for part in Path(path).parts:
        if not item.exists():
            break
        if not item.is_dir() or (item != Path(".") and (item / ".git").exists()):
            raise ValueError(f"Local path blocks template change: {item}")
        matches = [p.name for p in item.iterdir() if p.name.casefold() == part.casefold()]
        item /= part
        if (matches or item.exists()) and matches != [part]:
            raise ValueError(f"Unsafe path spelling: {item}")
        if item.is_symlink() or item.is_junction():
            raise ValueError(f"Unsafe local path: {item}")
    return Path(path)


def require_empty(target):
    directory = local_path(target)
    if directory.exists() and (not directory.is_dir() or any(
            target != "." or p.name != ".git" for p in directory.iterdir())):
        raise ValueError(f"Mount path must be empty: {directory}")


def mounts(backend, frontend):
    selected = [MountSpec("backend", backend, ("app/business", "tests/business"))]
    if frontend is not None:
        selected.append(MountSpec("frontend-module", frontend, ("renderers",)))
    for mount in selected:
        if mount.target_dir != ".":
            validate_path(mount.target_dir)
    if frontend is not None:
        a, b = Path(backend.casefold()), Path(frontend.casefold())
        if a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError("Mount paths cannot overlap")
    return selected


def entries(tree):
    data = run("git", "ls-tree", "-rz", tree, stdout=subprocess.PIPE).stdout
    for entry in data.split(b"\0"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            yield os.fsdecode(name), metadata


def validate_entry(mount, name, metadata):
    validate_path(name)
    folded = name.casefold()
    if metadata.split()[0] not in (b"100644", b"100755"):
        raise ValueError(f"Expected a regular template path: {name}")
    # Reject private names anywhere upstream, even outside the local snapshot.
    if any(mount.private_environment(part) for part in name.split("/")):
        raise ValueError(f"Private environment path in template: {name}. Manual migration required.")
    if folded.split("/")[0] == "application.json":
        raise ValueError(f"Template release touches protected path: {name}")
    for root in mount.protected_rel_paths:
        if (root + "/").startswith(folded + "/") or (
                folded.startswith(root + "/") and not name.startswith(root + "/")):
            raise ValueError(f"Unsafe protected path: {name}")


def mapped_entries(commit, selected):
    result = {}
    spellings = {}
    for mount in selected:
        for name, metadata in entries(f"{commit}:{mount.source_prefix}"):
            validate_entry(mount, name, metadata)
            path = mount.path(name)
            for part in (Path(path), *Path(path).parents):
                if spellings.setdefault(part.as_posix().casefold(), part.as_posix()) != part.as_posix():
                    raise ValueError(f"Conflicting path spellings: {path}")
            result[path] = metadata
    return result


def temporary_index(tree, command, *args):
    # Feed the same mapped paths to checkout and merge without changing the real index.
    with tempfile.TemporaryDirectory() as directory:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(directory) / "index"))
        records = b"".join(info + b"\t" + os.fsencode(name) + b"\0" for name, info in tree.items())
        run("git", "update-index", "-z", "--index-info", env=env, input=records)
        return run("git", command, *args, env=env, stdout=subprocess.PIPE).stdout.decode().strip()


def initialize(args):
    application_name(args.name)
    version(args.version)
    selected = mounts(args.dir, args.frontend_dir)
    for mount in selected:
        require_empty(mount.target_dir)
    number = tag_version(args.tag)
    commit = fetch_release(args.repo, number, args.fetch_from)
    temporary_index(mapped_entries(commit, selected), "checkout-index", "--all")
    baseline = {"version": number, "commit": commit}
    save(selected[0].path("application.json"), {
        "name": args.name, "version": args.version, "template": args.repo,
        "created_from": baseline, "baseline": baseline,
        "backend_dir": args.dir, "frontend_dir": args.frontend_dir,
    }, create=True)


def recorded_baseline(app, fetch_from):
    baseline = app["baseline"]
    commit = fetch_release(app["template"], baseline["version"], fetch_from)
    if commit != baseline["commit"]:
        raise ValueError("Recorded baseline and upstream tag disagree")
    return commit


def require_clean(pending):
    if pending.exists() or git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Start with a clean working tree and no pending upgrade")


def add_frontend(manifest, app, target, fetch_from):
    if app["frontend_dir"] is not None:
        raise ValueError("Frontend is already mounted")
    _, frontend = mounts(app["backend_dir"], target)
    require_empty(target)
    baseline = recorded_baseline(app, fetch_from)
    temporary_index(mapped_entries(baseline, [frontend]), "checkout-index", "--all")
    save(manifest, dict(app, frontend_dir=target))


# Only explicitly listed regular files from a trusted release can enter this set.
def identity_path(name):
    validate_path(name)
    return (re.fullmatch(
        r"app/business/light/(?:[a-z_][a-z_0-9]*\.py|README\.md|db/(?:__init__|v[0-9]+)\.py"
        r"|db/versions/[0-9]+_[a-z_0-9]+\.py)", name)
        and Path(name).stem not in {"ledger", "light_extensions"})


def unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate identity declaration key")
    return data


def identity_paths(mount, tree):
    manifest = tree.get(mount.path("startup.json"))
    if manifest is None:
        return set()
    data = json.loads(git("cat-file", "blob", manifest.split()[2].decode()), object_pairs_hook=unique_keys)
    try:
        upgrade = data["upgrade"]
        names = upgrade["light_managed"]
        if (type(data["schema_version"]) is not int or data["schema_version"] != 2
                or data["template"] != "agent" or data["profile"] != "agent"
                or upgrade["business_roots"] != list(mount.protected_rel_paths)
                or not isinstance(names, list) or len(names) != len(set(names))
                or not all(identity_path(name) for name in names)):
            raise ValueError("Unapproved identity declaration")
    except (KeyError, TypeError):
        raise ValueError("Invalid identity declaration") from None
    paths = {mount.path(name) for name in names}
    if not paths <= tree.keys():
        raise ValueError("Missing identity release file")
    return paths


def verify_identity(paths, expected):
    if not paths:
        return
    index = {}
    records = run("git", "--literal-pathspecs", "ls-files", "-sz", "--", *sorted(paths),
                  stdout=subprocess.PIPE).stdout
    for entry in records.split(b"\0"):
        if entry:
            info, name = entry.split(b"\t", 1)
            mode, oid, stage = info.split()
            if stage != b"0":
                raise ValueError("Unresolved identity conflict")
            index[os.fsdecode(name)] = mode + b" blob " + oid
    for path in sorted(paths):
        item = local_path(path)
        if (expected.get(path) != index.get(path)
                or (path not in expected and item.exists())
                or (path in expected and not item.is_file())):
            raise ValueError(f"Local identity conflict: {path}")
        if path in expected:
            # Validate the worktree even if Git marks this entry assume-unchanged.
            oid = expected[path].split()[2]
            content = item.read_bytes()
            for raw in (content, content.replace(b"\r\n", b"\n")):
                digest = hashlib.new("sha1" if len(oid) == 40 else "sha256")
                digest.update(b"blob %d\0" % len(raw))
                digest.update(raw)
                if digest.hexdigest().encode() == oid:
                    break
            else:
                raise ValueError(f"Edited identity file: {path}")


def merge_startup(mount, previous, release, current):
    """Merge public declarations by key. Private values never participate."""
    path = mount.path("startup.json")
    if path not in release:
        return

    def declaration(tree):
        data = json.loads(git("cat-file", "blob", tree[path].split()[2].decode()), object_pairs_hook=unique_keys)
        if data["schema_version"] != 2 or not isinstance(data["business_inputs"], list):
            raise ValueError("Expected startup declaration v2")
        return data

    old, upstream, local = map(declaration, (previous, release, current))
    if local == old:
        return
    if local["upgrade"] != old["upgrade"] or upstream["business_inputs"] != old["business_inputs"]:
        raise ValueError("Customized upgrade or business declaration")
    upstream["business_inputs"] = local["business_inputs"]
    keys = [i["key"] for i in upstream["inputs"] + upstream["business_inputs"]]
    if len(set(keys)) != len(keys):
        raise ValueError("Business configuration conflicts with framework")
    for key in old.keys() - {"business_inputs", "inputs"}:
        if local[key] != old[key]:
            raise ValueError("Customized startup field: " + key)
    original = {i["key"]: i for i in old["inputs"]}
    selected = {i["key"]: i for i in local["inputs"]}
    if selected.keys() != original.keys() or len(selected) != len(local["inputs"]):
        raise ValueError("Use business_inputs for business configuration")
    updated = {i["key"]: i for i in upstream["inputs"]}
    for key, item in selected.items():
        if item == original[key]:
            continue
        if (key not in updated or not item.get("derive")
                or dict(item, defaults=original[key]["defaults"]) != original[key]
                or updated[key].get("derive") != item["derive"]):
            raise ValueError("Customized startup input: " + key)
        updated[key]["defaults"] = item["defaults"]
    previous[path] = current[path]
    payload = (json.dumps(upstream, ensure_ascii=False, indent=2) + "\n").encode()
    oid = run("git", "hash-object", "-w", "--stdin", input=payload, stdout=subprocess.PIPE).stdout.strip()
    release[path] = b"100644 blob " + oid


def identity_upgrade(mount, previous, release, current):
    old, new = identity_paths(mount, previous), identity_paths(mount, release)
    if not old and not new:
        if any(path.startswith(mount.path("app/business/light/")) for path in previous.keys() | release.keys()):
            raise ValueError("Unknown identity baseline. Manual migration required.")
        return set()
    if not old or not old <= new:
        raise ValueError("Missing or withdrawn identity baseline. Manual migration required.")
    for path in new:
        if previous.get(path) != current.get(path) or path not in old and path in previous:
            raise ValueError(f"Customized identity file: {path}")
        if path in old and ("/versions/" in path or re.search(r"/db/v\d+\.py$", path)):
            if previous[path] != release[path]:
                raise ValueError(f"Published identity migration changed: {path}")
    verify_identity(new, previous)
    return new


def managed(path, selected, identity=()):
    if path in identity:
        return True
    for mount in selected:
        relative = mount.relative(path)
        if relative is not None:
            return not mount.protected(relative)
    return False


def protected_snapshot(selected, identity=()):
    # Limit recursive enumeration to business directories, including ignored files.
    directories = []
    files = []
    for mount in selected:
        for rel in mount.protected_rel_paths:
            root = local_path(mount.path(rel))
            if root.exists() and not root.is_dir():
                raise ValueError(f"Unsafe protected path: {root}")
            directories.append(root.as_posix())
        target = Path(mount.target_dir)
        if target.is_dir():
            files.extend(item for item in target.iterdir()
                         if mount.protected(item.name) and (item.is_symlink() or not item.is_dir()))
    data = run("git", "--literal-pathspecs", "ls-files", "-coz", "--", *directories,
               stdout=subprocess.PIPE).stdout
    files.extend(Path(os.fsdecode(entry)) for entry in data.split(b"\0") if entry)
    snapshot = {}
    for item in files:
        if item.as_posix() in identity:
            continue
        info = item.lstat()
        if item.is_symlink():
            content = os.readlink(item)
        elif stat.S_ISREG(info.st_mode):
            with item.open("rb") as stream:
                content = hashlib.file_digest(stream, "blake2b").digest()
        else:
            raise ValueError(f"Unsafe protected path: {item}")
        snapshot[item.as_posix()] = (info.st_mode, content)
    return snapshot


def check_invariants(selected, start, snapshot, identity=()):
    if snapshot != protected_snapshot(selected, identity):
        raise ValueError("Protected files changed unexpectedly")
    for flags in ([], ["--cached"]):
        data = run("git", "diff", *flags, "--raw", "-z", "--no-renames", start, "--",
                   stdout=subprocess.PIPE).stdout
        for name in data.split(b"\0")[1::2]:
            if not managed(os.fsdecode(name), selected, identity):
                raise ValueError(f"Change outside permitted paths: {os.fsdecode(name)}")


def upgrade(tag, pending, app, selected, fetch_from):
    number = tag_version(tag)
    branch = git("branch", "--show-current")
    if branch in ("", "main", "stable"):
        raise ValueError("Start on an upgrade branch other than main or stable")
    old = version(app["baseline"]["version"])
    if tuple(map(int, number.split("."))) <= tuple(map(int, old.split("."))):
        raise ValueError("Choose a newer template release")
    start = git("rev-parse", "HEAD")
    base = recorded_baseline(app, fetch_from)
    target = fetch_release(app["template"], number, fetch_from)
    if subprocess.run(["git", "merge-base", "--is-ancestor", base, target]).returncode:
        raise ValueError("Recorded baseline must be an ancestor of the target release")
    previous, release = mapped_entries(base, selected), mapped_entries(target, selected)
    print(f"Review migration notes: git show {target}:docs/releases/notes/{tag}.md")
    current = dict(entries(start))
    identity = identity_upgrade(selected[0], previous, release, current)
    merge_startup(selected[0], previous, release, current)
    revisions = selected[0].path("app/framework/db/alembic/versions/")
    for path, info in previous.items():
        if path.startswith(revisions) and (release.get(path) != info or current.get(path) != info):
            raise ValueError(f"Published framework migration changed: {path}")
    for path in sorted(previous.keys() | release.keys()):
        if not managed(path, selected, identity):
            if previous.get(path) != release.get(path):
                print(f"Excluded business sample: {path}")
            previous.pop(path, None)
            release.pop(path, None)
        elif previous.get(path) != release.get(path):
            item = local_path(path)
            if path not in current and item.exists():
                raise ValueError(f"Local path blocks template change: {path}")
    snapshot = protected_snapshot(selected, identity)
    unchanged = {path: info for path, info in current.items() if not managed(path, selected, identity)}
    old_tree = temporary_index(previous | unchanged, "write-tree")
    new_tree = temporary_index(release | unchanged, "write-tree")
    state = {"branch": branch, "start": start, "backend_dir": app["backend_dir"],
             "frontend_dir": app["frontend_dir"], "from": app["baseline"],
             "target": {"version": number, "commit": target}}
    save(pending, state, create=True)
    # Use one explicit base for both mounts without joining unrelated Git histories.
    try:
        result = subprocess.run(["git", "merge-recursive", "--no-renames", old_tree, "--", start, new_tree])
        if result.returncode and not (result.returncode == 1 and git("ls-files", "-u")):
            raise ValueError("Merge failed; inspect working tree before retrying")
        check_invariants(selected, start, snapshot, identity)
        verify_identity(identity, release)
    except Exception:
        pending.unlink()
        raise
    if result.returncode:
        raise ValueError("Resolve conflicts, stage resolutions, validate and run finish")
    print("Review the changes, validate and run finish.")


def finish(pending, manifest, app):
    state = read(pending)
    if (git("branch", "--show-current") != state["branch"] or git("rev-parse", "HEAD") != state["start"]
            or app["baseline"] != state["from"] or app["backend_dir"] != state["backend_dir"]
            or app["frontend_dir"] != state["frontend_dir"] or git("ls-files", "-u")):
        raise ValueError("Return to the original upgrade branch and resolve conflicts before committing")
    if git("--literal-pathspecs", "diff", "HEAD", "--", manifest.as_posix()):
        raise ValueError("Application manifest changed during upgrade")
    declaration = local_path(manifest.with_name("template.json"))
    expected = {"repository": app["template"], "version": state["target"]["version"]}
    if read(declaration) != expected or json.loads(git("show", ":" + declaration.as_posix())) != expected:
        raise ValueError("Working and staged template declaration must match upgrade target")
    backend = mounts(app["backend_dir"], None)[0]
    release = mapped_entries(state["target"]["commit"], [backend])
    paths = identity_paths(backend, release)
    if paths:
        previous = mapped_entries(state["from"]["commit"], [backend])
        merge_startup(backend, previous, release, dict(entries(state["start"])))
        verify_identity(paths | {backend.path("startup.json")}, release)
    save(manifest, dict(app, baseline=state["target"]))
    git("--literal-pathspecs", "add", "--", manifest.as_posix())
    pending.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("name")
    init.add_argument("version")
    init.add_argument("--from", required=True, dest="repo")
    init.add_argument("--tag", required=True)
    init.add_argument("--dir", default="agent")
    init.add_argument("--frontend-dir")
    add = commands.add_parser("add-frontend")
    add.add_argument("--frontend-dir", "--f", required=True)
    update = commands.add_parser("upgrade")
    update.add_argument("tag")
    for command in (init, add, update):
        command.add_argument("--fetch-from", type=fetch_source, metavar="SOURCE",
                             help="Fetch tags from a local clone or mirror without changing the template identity")
    commands.add_parser("finish")
    args = parser.parse_args()
    os.chdir(git("rev-parse", "--show-toplevel"))
    pending = Path(git("rev-parse", "--git-path", "template-upgrade.json"))
    if args.command == "init":
        initialize(args)
        return
    installed = Path(__file__).resolve().parents[1]
    if not installed.is_relative_to(Path.cwd()):
        raise ValueError("Run the installed service script. Legacy v0.1.x applications require manual migration")
    service = installed.relative_to(Path.cwd())
    manifest = local_path(service / "application.json")
    app = read(manifest)
    if "backend_dir" not in app or "frontend_dir" not in app:
        raise ValueError("Legacy v0.1.x whole-repository applications require manual migration")
    if app["backend_dir"] != service.as_posix():
        raise ValueError("Expected backend_dir to match the installed script")
    selected = mounts(service.as_posix(), app["frontend_dir"])
    if args.command == "finish":
        finish(pending, manifest, app)
        return
    require_clean(pending)
    if args.command == "add-frontend":
        add_frontend(manifest, app, args.frontend_dir, args.fetch_from)
    else:
        upgrade(args.tag, pending, app, selected, args.fetch_from)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
