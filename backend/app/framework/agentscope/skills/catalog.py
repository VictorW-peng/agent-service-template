"""Bind the explicit deployment manifest to one attempt."""
import asyncio
import logging
from collections import Counter
from collections.abc import Mapping
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from agentscope.skill import LocalSkillLoader, Skill
from agentscope.tool._builtin import SkillViewer

from ...tools.declarations import PolicyRef, policy_ref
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
    policy: PolicyRef = PolicyRef()
    scripts: Mapping[str, PolicyRef] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "scripts", MappingProxyType(dict(self.scripts)))

    def policy_for(self, script):
        return self.scripts.get(script, self.policy)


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


def valid_script_name(script):
    return (isinstance(script, str) and script.endswith(".py")
            and all(valid_segment(part) and not part.startswith(".") for part in script.split("/")))


def script_policies(item, validate_policy, warn):
    defaults = {key: item[key] for key in ("operation", "result") if key in item}

    def checked(script, value):
        try:
            if not isinstance(value, dict):
                raise ValueError("invalid policy")
            ref = policy_ref(defaults | value)
            if validate_policy is not None:
                validate_policy(item["name"], script, ref)
            return ref
        except ValueError:
            if warn is None:
                raise
            # Keep the invalid override present so it cannot inherit the default.
            warn("invalid_policy")
            return PolicyRef()

    default = checked(None, {}) if defaults else PolicyRef()
    overrides = item.get("scripts", {})
    if not isinstance(overrides, dict):
        raise ValueError("scripts must be an object")
    scripts = {}
    for index, (script, value) in enumerate(overrides.items(), 1):
        try:
            if not valid_script_name(script):
                raise ValueError("invalid script name")
            scripts[script] = checked(script, value)
        except ValueError as exc:
            raise ValueError(f"scripts entry {index}: {exc}") from None
    return default, scripts


def entries(root, data, warn, validate_policy=None):
    if data.keys() != {"skills"} or not isinstance(data["skills"], list):
        raise ValueError("invalid enabled.json skills")
    names = Counter(item["name"].casefold() for item in data["skills"]
                    if isinstance(item, dict) and valid_segment(item.get("name")))
    for position, item in enumerate(data["skills"], 1):
        name = item.get("name") if isinstance(item, dict) else None
        if (not valid_segment(name) or item.keys() - {"name", "release", "allow_scripts", "operation", "result", "scripts"}
                or ("release" in item and not valid_segment(item["release"]))
                or type(item.get("allow_scripts", False)) is not bool):
            reason = "invalid_entry"
        elif names[name.casefold()] > 1:
            reason = "duplicate_name"
        else:
            try:
                policies = script_policies(item, validate_policy, warn)
            except ValueError as exc:
                if warn is None:
                    raise ValueError(f"enabled.json entry {position}: {exc}") from None
                warn("invalid_policy")
                policies = PolicyRef(), {}
            yield name, root / name / item.get("release", ""), item, policies
            continue
        if warn is not None:
            warn(reason)
        elif isinstance(item, dict) and item.keys() & {"operation", "result", "scripts"}:
            raise ValueError(f"enabled.json entry {position}: {reason}")


def read_manifest(root):
    check_directory(root)
    path = root / "enabled.json"
    _, expected = inspect_path(path)
    with checked_file(path, expected) as stream:
        data = parse_object(stream.read().decode("utf-8-sig"))
    return data, expected


def validate_skill_policies(root, validate_policy) -> dict[str, tuple[PolicyRef, Mapping[str, PolicyRef]]]:
    if root is None:
        return {}
    try:
        data, _ = read_manifest(root)
    except OSError:
        # Unavailable folders remain optional. A readable bad declaration must fail startup.
        return {}
    except (ValueError, RecursionError):
        raise ValueError("invalid enabled.json manifest") from None
    return {name: policies for name, _, _, policies in entries(root, data, None, validate_policy)}


def copy_enabled(root, directory, warn, validate_policy):
    data, expected = read_manifest(root)
    copied = []
    for name, source, item, policies in entries(root, data, warn, validate_policy):
        folder = directory / name
        try:
            copy_package(source, folder)
            if skill_metadata((folder / "SKILL.md").read_text(encoding="utf-8-sig"))[0] != name:
                raise ValueError("name_mismatch")
        except (OSError, ValueError, RecursionError):
            warn("invalid_package")
            continue
        copied.append((name, folder, item, policies))
    check_directory(root)
    if inspect_path(root / "enabled.json") != (False, expected):
        raise ValueError("manifest_changed")
    return copied


async def load(snapshot, root, directory, warn, validate_policy):
    try:
        items = await asyncio.to_thread(copy_enabled, root, directory, warn, validate_policy)
    except (OSError, ValueError, RecursionError):
        warn("invalid_manifest")
        items = []
    for name, folder, item, policies in items:
        try:
            skill, = await LocalSkillLoader(directory=str(folder), scan_subdir=False).list_skills()
            if skill.name != name or Path(skill.dir) != folder:
                raise ValueError
        except (OSError, ValueError, RecursionError):
            warn("invalid_package")
            continue
        snapshot.packages[name] = Package(folder, skill, item.get("allow_scripts", False), item.get("release"), *policies)


async def recover_skills(private, app_id):
    try:
        await asyncio.to_thread(recover_directories, private, app_id)
    except (OSError, ValueError):
        catalog_log(logger, "skill", "skill_workspace_unavailable", agent_id=app_id)


@asynccontextmanager
async def open_skills(root, run_id, *, app_id, private=None, validate_policy=None):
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
            await joined(load(snapshot, root, directory, warn, validate_policy))
        yield snapshot


async def joined(operation):
    # asyncio.to_thread and the SDK loader can still hold open files after cancellation.
    pending = asyncio.create_task(operation)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        await asyncio.gather(pending, return_exceptions=True)
        raise
