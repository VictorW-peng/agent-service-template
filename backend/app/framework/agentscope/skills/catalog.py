"""Bind the explicit deployment manifest to one attempt."""
import asyncio
import logging
from collections import Counter
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from agentscope.skill import LocalSkillLoader, Skill
from agentscope.tool._builtin import SkillViewer

from .files import attempt_directory, check_directory, checked_file, copy_package, inspect_path, recover_directories
from .package import parse_object, skill_metadata, valid_segment

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Package:
    root: Path
    skill: Skill
    allow_scripts: bool


class SkillSnapshot:
    def __init__(self, enabled):
        self.enabled = enabled
        self.packages: dict[str, Package] = {}
        self.viewer = SkillViewer(self.available)
        self.pending = {}
        self.sent_selected = frozenset()

    @property
    def selected(self):
        return self.sent_selected.union(self.pending.values())

    async def available(self, groups):
        return {name: item.skill for name, item in self.packages.items()}


def entries(root, data, app_id):
    if data.keys() != {"skills"} or not isinstance(data["skills"], list):
        raise ValueError
    names = Counter(item["name"].casefold() for item in data["skills"]
                    if isinstance(item, dict) and valid_segment(item.get("name")))
    for i, item in enumerate(data["skills"], 1):
        name = item.get("name") if isinstance(item, dict) else None
        if (not valid_segment(name) or item.keys() - {"name", "release", "allow_scripts"}
                or ("release" in item and not valid_segment(item["release"]))
                or type(item.get("allow_scripts", False)) is not bool):
            logger.warning("app=%s enabled.json[%d] skill=%r invalid_entry", app_id, i, name)
        elif names[name.casefold()] > 1:
            logger.warning("app=%s enabled.json[%d] skill=%r duplicate_name", app_id, i, name)
        else:
            yield name, root / name / item.get("release", ""), item.get("allow_scripts", False)


def copy_enabled(root, directory, app_id):
    check_directory(root)
    path = root / "enabled.json"
    _, expected = inspect_path(path)
    with checked_file(path, expected) as stream:
        data = parse_object(stream.read().decode("utf-8-sig"))
    copied = []
    for name, source, allowed in entries(root, data, app_id):
        folder = directory / name
        try:
            copy_package(source, folder)
            if skill_metadata((folder / "SKILL.md").read_text(encoding="utf-8-sig"))[0] != name:
                raise ValueError("name_mismatch")
        except (OSError, ValueError, RecursionError) as exc:
            reason = str(exc) if type(exc) is ValueError else type(exc).__name__
            logger.warning("app=%s skill=%r invalid_package reason=%s", app_id, name, reason)
            continue
        copied.append((name, folder, allowed))
    check_directory(root)
    if inspect_path(path) != (False, expected):
        raise ValueError("manifest_changed")
    return copied


async def load(snapshot, root, directory, app_id, run_id):
    try:
        items = await asyncio.to_thread(copy_enabled, root, directory, app_id)
    except (OSError, ValueError, RecursionError):
        logger.warning("app=%s run=%s enabled.json invalid_manifest", app_id, run_id)
        items = []
    for name, folder, allowed in items:
        try:
            skill, = await LocalSkillLoader(directory=str(folder), scan_subdir=False).list_skills()
            if skill.name != name or Path(skill.dir) != folder:
                raise ValueError
        except (OSError, ValueError, RecursionError):
            logger.warning("app=%s skill=%r invalid_package", app_id, name)
            continue
        snapshot.packages[name] = Package(folder, skill, allowed)


async def recover_skills(private, app_id):
    try:
        await asyncio.to_thread(recover_directories, private, app_id)
    except (OSError, ValueError):
        logger.warning("app=%s skill_workspace_unavailable", app_id)


@asynccontextmanager
async def open_skills(root, run_id, *, app_id, private=None):
    snapshot = SkillSnapshot(root is not None)
    if root is None:
        yield snapshot
        return
    with ExitStack() as stack:
        try:
            directory = stack.enter_context(attempt_directory(private, app_id))
        except (OSError, ValueError):
            logger.warning("app=%s run=%s skill_workspace_unavailable", app_id, run_id)
        else:
            await joined(load(snapshot, root, directory, app_id, run_id))
        yield snapshot


async def joined(operation):
    # asyncio.to_thread and the SDK loader can still hold open files after cancellation.
    pending = asyncio.create_task(operation)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        await asyncio.gather(pending, return_exceptions=True)
        raise
