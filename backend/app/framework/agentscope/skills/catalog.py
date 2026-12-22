"""Bind the explicit deployment manifest to one attempt."""
import asyncio
import logging
from collections import Counter
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from agentscope.skill import LocalSkillLoader, Skill
from agentscope.tool._builtin import SkillViewer

from ...tools.diagnostics import catalog_log
from .files import attempt_directory, check_directory, checked_file, copy_package, inspect_path, recover_directories
from .package import parse_object, skill_metadata, valid_segment

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Package:
    root: Path
    skill: Skill
    allow_scripts: bool
    release: str | None


class SkillSnapshot:
    def __init__(self, enabled):
        self.enabled = enabled
        self.packages: dict[str, Package] = {}
        self.viewer = SkillViewer(self.available)
        self.pending = {}
        self.pending_pages = {}
        self.sent_pages = {}
        self.sent_selected = frozenset()

    @property
    def selected(self):
        return self.sent_selected.union(self.pending.values())

    async def available(self, groups):
        return {name: item.skill for name, item in self.packages.items()}


def entries(root, data, warn):
    if data.keys() != {"skills"} or not isinstance(data["skills"], list):
        raise ValueError
    names = Counter(item["name"].casefold() for item in data["skills"]
                    if isinstance(item, dict) and valid_segment(item.get("name")))
    for item in data["skills"]:
        name = item.get("name") if isinstance(item, dict) else None
        if (not valid_segment(name) or item.keys() - {"name", "release", "allow_scripts"}
                or ("release" in item and not valid_segment(item["release"]))
                or type(item.get("allow_scripts", False)) is not bool):
            warn("invalid_entry")
        elif names[name.casefold()] > 1:
            warn("duplicate_name")
        else:
            yield name, root / name / item.get("release", ""), item.get("allow_scripts", False), item.get("release")


def copy_enabled(root, directory, warn):
    check_directory(root)
    path = root / "enabled.json"
    _, expected = inspect_path(path)
    with checked_file(path, expected) as stream:
        data = parse_object(stream.read().decode("utf-8-sig"))
    copied = []
    for name, source, allowed, release in entries(root, data, warn):
        folder = directory / name
        try:
            copy_package(source, folder)
            if skill_metadata((folder / "SKILL.md").read_text(encoding="utf-8-sig"))[0] != name:
                raise ValueError("name_mismatch")
        except (OSError, ValueError, RecursionError):
            warn("invalid_package")
            continue
        copied.append((name, folder, allowed, release))
    check_directory(root)
    if inspect_path(path) != (False, expected):
        raise ValueError("manifest_changed")
    return copied


async def load(snapshot, root, directory, warn):
    try:
        items = await asyncio.to_thread(copy_enabled, root, directory, warn)
    except (OSError, ValueError, RecursionError):
        warn("invalid_manifest")
        items = []
    for name, folder, allowed, release in items:
        try:
            skill, = await LocalSkillLoader(directory=str(folder), scan_subdir=False).list_skills()
            if skill.name != name or Path(skill.dir) != folder:
                raise ValueError
        except (OSError, ValueError, RecursionError):
            warn("invalid_package")
            continue
        snapshot.packages[name] = Package(folder, skill, allowed, release)


async def recover_skills(private, app_id):
    try:
        await asyncio.to_thread(recover_directories, private, app_id)
    except (OSError, ValueError):
        catalog_log(logger, "skill", "skill_workspace_unavailable", agent_id=app_id)


@asynccontextmanager
async def open_skills(root, run_id, *, app_id, private=None):
    snapshot = SkillSnapshot(root is not None)
    if root is None:
        yield snapshot
        return

    def warn(reason):
        catalog_log(logger, "skill", reason, agent_id=app_id, run_id=run_id)

    with ExitStack() as stack:
        try:
            directory = stack.enter_context(attempt_directory(private, app_id))
        except (OSError, ValueError):
            warn("skill_workspace_unavailable")
        else:
            await joined(load(snapshot, root, directory, warn))
        yield snapshot


async def joined(operation):
    # asyncio.to_thread and the SDK loader can still hold open files after cancellation.
    pending = asyncio.create_task(operation)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        await asyncio.gather(pending, return_exceptions=True)
        raise
