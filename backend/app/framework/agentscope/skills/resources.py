"""Access only selected packages, through purpose-specific paths."""
import asyncio
import ntpath
from contextlib import asynccontextmanager

from agentscope.message import ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase, ToolResponse

from ..context.readback import UNAVAILABLE
from .catalog import joined
from .files import check_directory, checked_file, inspect_path


class ReadSkillFile(ToolBase):
    name = "read_skill_file"
    description = "按已选 Skill 的包内相对路径读取 UTF-8 资料。SKILL.md 续读正文，start 从 0 起，count 最多 16384 字符。"
    is_read_only = True
    is_concurrency_safe = True
    input_schema = {
        "type": "object", "additionalProperties": False, "required": ["skill", "path"],
        "properties": {"skill": {"type": "string"}, "path": {"type": "string"},
                       "start": {"type": "integer", "default": 0}, "count": {"type": "integer", "default": 8192}},
    }

    async def check_permissions(self, tool_input, context):
        return PermissionDecision(PermissionBehavior.ALLOW, "Private Skill resource")


def resolve(snapshot, skill, relative, purpose):
    if not isinstance(skill, str) or skill not in snapshot.sent_selected:
        raise ValueError
    return _resolve(snapshot.packages[skill], relative, purpose)


def script_available(snapshot, skill, script):
    """Check a historical source without selecting its package for new execution."""
    package = snapshot.packages.get(skill)
    if package is None:
        return False
    try:
        _resolve(package, script, "script")
    except (OSError, ValueError):
        return False
    return True


def _resolve(package, relative, purpose):
    if not isinstance(relative, str) or "\\" in relative:
        raise ValueError
    parts = relative.split("/")
    if any(not part or part.startswith(".") or ":" in part or ntpath.isreserved(part) for part in parts):
        raise ValueError
    root = package.root
    if purpose == "script":
        if not package.allow_scripts or not parts[-1].endswith(".py"):
            raise ValueError
        root = root / "scripts"
    elif purpose == "asset":
        if parts[0] != "assets" or len(parts) < 2:
            raise ValueError
    elif purpose != "text" or parts[0].casefold() in {"scripts", "vendor", "requirements.txt", "skill-package.json"}:
        raise ValueError
    path = root.joinpath(*parts)
    check_directory(path.parent)
    if inspect_path(path)[0] or path.resolve(strict=True) != path:
        raise ValueError
    return path


async def read_asset(attempt, skill, relative):
    def read():
        path = resolve(attempt.skills, skill, relative, "asset")
        limit = 16 * 1024 * 1024
        with checked_file(path, inspect_path(path)[1]) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError
        return data

    async with reading(attempt, "skill_read") as used:
        try:
            data = await joined(asyncio.to_thread(read))
        except (OSError, ValueError):
            raise ValueError("Skill asset unavailable") from None
        used(skill, relative)
        return data


def read_text(snapshot, skill, relative):
    path = resolve(snapshot, skill, relative, "text")
    if path.name == "SKILL.md" and path.parent == snapshot.packages[skill].root:
        return snapshot.packages[skill].skill.markdown
    with checked_file(path, inspect_path(path)[1]) as stream:
        value = stream.read().decode("utf-8-sig")
    if "\x00" in value:
        raise ValueError
    return value


@asynccontextmanager
async def reading(attempt, kind, key=None):
    """Record the verified read before fitting a model page or granting any new access."""
    step = (attempt.observation.start_step(kind, parent_step_id=attempt.model_parents.get(key))
            if attempt.observation is not None else None)
    resources = {}

    def used(skill, path):
        resources.update(initiator="model" if key is not None else "business", skill_name=skill,
                         skill_release=attempt.skills.packages[skill].release, path=path)

    status = "failed"
    try:
        yield used
        status = "ok" if resources else "unavailable"
    except asyncio.CancelledError:
        status = "interrupted"
        raise
    finally:
        if step is not None:
            if key is not None and resources:
                attempt.skills.pending_pages[key] = step.step_id
            await step.close(status, resources=resources)


class SkillReader:
    def __init__(self, attempt):
        self.attempt = attempt
        self.snapshot = attempt.skills

    async def view(self, args, key, state):
        async with reading(self.attempt, "skill_view", key) as used:
            name = args.get("skill")
            if (args.keys() != {"skill"} or not isinstance(name, str)
                    or name not in self.attempt.capabilities.sent_skills):
                return UNAVAILABLE
            chunk = await self.snapshot.viewer.call(skill=name, _agent_state=state)
            result = ToolResponse().append_chunk(chunk)
            if result.state != ToolResultState.SUCCESS:
                return UNAVAILABLE
            used(name, "SKILL.md")
        page = await self.page(result.content[0].text, key, 0, 16384)
        if page["status"] == "ok":
            self.snapshot.pending[key] = name
        return page

    async def read(self, args, key, state):
        async with reading(self.attempt, "skill_read", key) as used:
            start, count = args.get("start", 0), args.get("count", 8192)
            if (args.keys() - {"skill", "path", "start", "count"} or type(start) is not int or start < 0
                    or type(count) is not int or not 0 < count <= 16384):
                return UNAVAILABLE
            try:
                value = await joined(asyncio.to_thread(read_text, self.snapshot, args.get("skill"), args.get("path")))
            except (ValueError, OSError):
                return UNAVAILABLE
            if start and start >= len(value):
                return UNAVAILABLE
            used(args["skill"], args["path"])
        return await self.page(value, key, start, count)

    async def page(self, value, key, start, count):
        end = min(start + count, len(value))
        page = dict(status="ok", data=value[start:end], start=start, returned=end - start,
                    total=len(value), partial=bool(start or end < len(value)), next=end)
        return await self.attempt.offloader.fit_private_page(key, page)
