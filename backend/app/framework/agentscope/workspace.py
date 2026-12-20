"""Map SDK workspace bindings to private, server-generated session directories."""

import re
import shutil
from pathlib import Path

from agentscope.app.workspace_manager import LocalWorkspaceManager
from agentscope.workspace._utils import DEFAULT_SESSIONS_DIR


class SessionWorkspaceManager(LocalWorkspaceManager):
    def __init__(self, root, user, app_id):
        self.root = Path(root).resolve()
        self.identity = user, app_id
        super().__init__(str(self.root))

    def directory(self, user_id, agent_id, session_id, *, legacy=False):
        if (user_id, agent_id) != self.identity or not all(
            re.fullmatch("[a-f0-9]{32}", key) for key in (agent_id, session_id)
        ):
            raise ValueError("Invalid workspace identity")
        path = self.root / agent_id if legacy else self.root / "sessions" / agent_id / session_id
        if path.resolve() != path or (path / DEFAULT_SESSIONS_DIR).resolve() != path / DEFAULT_SESSIONS_DIR:
            raise ValueError("Invalid workspace path")
        return path

    async def assign_workspace_id(self, user_id, agent_id, session_id):
        self.directory(user_id, agent_id, session_id)
        return "session-" + session_id

    async def get_workspace(self, user_id, agent_id, session_id, workspace_id=None):
        path = self.directory(user_id, agent_id, session_id)
        expected = "session-" + session_id
        if workspace_id is not None and workspace_id != expected:
            raise ValueError("Workspace does not belong to this session")
        # The local SDK uses agent_id only as a relative directory here.
        return await super().get_workspace(user_id, str(path.relative_to(self.root)), session_id, expected)

    async def legacy_workspace(self, user, agent_id, sid):
        # Never consult an old workspace binding for current user operations.
        self.directory(user, agent_id, sid, legacy=True)
        return await super().get_workspace(user, agent_id, sid, "legacy-" + agent_id)

    async def remove(self, user, agent_id, sid):
        await self.close("session-" + sid)
        path = self.directory(user, agent_id, sid)
        if path.exists():
            shutil.rmtree(path)
