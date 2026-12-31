from functools import wraps
from itertools import batched
from pathlib import Path

from agentscope.app.storage._sql._tables import MessageRow, SessionRow
from agentscope.message import Msg
from agentscope.workspace._utils import DEFAULT_SESSIONS_DIR
from asyncpg import PostgresError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..runtime.errors import StorageError

PURGE_BATCH_SIZE = 1000
READ_BATCH_SIZE = 500


def sdk_storage_operation(operation):
    @wraps(operation)
    async def translated(*args, **kwargs):
        try:
            return await operation(*args, **kwargs)
        except (PostgresError, SQLAlchemyError) as exc:
            raise StorageError() from exc

    return translated


class SessionStorage:
    """SDK-backed session operations shared by the agent service and history reader."""

    async def session_record(self, sid, *, legacy=False):
        record = await self.storage.get_session(self.user, self.agent_id, sid)
        if record is not None:
            if (record.user_id, record.agent_id, record.id) != (self.user, self.agent_id, sid):
                raise StorageError("Unexpected SDK session")
            if not legacy and record.config.workspace_id != await self.workspace.assign_workspace_id(
                self.user, self.agent_id, sid
            ):
                raise StorageError("Unexpected SDK workspace")
        return record

    async def reply(self, sid, reply_id):
        # SDK SQL reads by (session_id, msg_id). Confirm the decoded payload too.
        message = await self.storage.get_message(self.user, sid, reply_id)
        if message is not None and message.id != reply_id:
            raise StorageError("Unexpected SDK reply")
        return message

    @sdk_storage_operation
    async def title(self, sid):
        record = await self.session_record(sid)
        return record.config.name if record else None

    @sdk_storage_operation
    async def titles(self, session_ids):
        # Project just the name and workspace binding from the SDK JSON payload.
        # The same payload also contains the entire conversation state.
        query = select(SessionRow.id, SessionRow.payload["config", "name"].as_string(),
                       SessionRow.payload["config", "workspace_id"].as_string()).where(
            SessionRow.user_id == self.user, SessionRow.agent_id == self.agent_id)
        names = {}
        async with self.engine.connect() as conn:
            for ids in batched(session_ids, READ_BATCH_SIZE):
                rows = await conn.execute(query.where(SessionRow.id.in_(ids)))
                for sid, name, workspace_id in rows:
                    if workspace_id != await self.workspace.assign_workspace_id(self.user, self.agent_id, sid):
                        raise StorageError("Unexpected SDK workspace")
                    names[sid] = name
        return names

    @sdk_storage_operation
    async def delete_session(self, sid, *, legacy=False):
        record = await self.session_record(sid, legacy=legacy)
        if legacy:
            workspace = await self.workspace.legacy_workspace(self.user, self.agent_id, sid)
        else:
            workspace = await self.workspace.get_workspace(self.user, self.agent_id, sid)
        await workspace.purge_session(agent_id=self.agent_id, session_id=sid)
        # SDK purge logs file-removal errors. Keep the template tombstone until
        # we can confirm the local session directory has actually disappeared.
        try:
            (Path(workspace.workdir) / DEFAULT_SESSIONS_DIR / sid).lstat()
        except FileNotFoundError:
            pass
        else:
            raise OSError("Session workspace cleanup incomplete")
        if record is not None:
            await self._trim_message_batches(sid)
        await self.session_service.delete_session(self.user, self.agent_id, sid)
        if not legacy:
            await self.workspace.remove(self.user, self.agent_id, sid)

    async def _trim_message_batches(self, sid):
        # SDK 2.0.12 deletes the entire session in one transaction. Leave it one batch.
        messages = MessageRow.__table__
        owned = messages.c.session_id == sid
        batch = (select(messages.c.msg_id).where(owned).order_by(messages.c.msg_id)
                 .offset(PURGE_BATCH_SIZE).limit(PURGE_BATCH_SIZE))
        while True:
            async with self.engine.begin() as conn:
                result = await conn.execute(messages.delete().where(owned, messages.c.msg_id.in_(batch)))
            if result.rowcount < PURGE_BATCH_SIZE:
                return

    @sdk_storage_operation
    async def read_replies(self, sid, reply_ids):
        if not reply_ids:
            return []
        if len(reply_ids) == 1:
            messages = {reply_ids[0]: await self.reply(sid, reply_ids[0])}
        else:
            messages = {}
            query = select(MessageRow.msg_id, MessageRow.payload).where(MessageRow.session_id == sid)
            async with self.engine.connect() as conn:
                for ids in batched(dict.fromkeys(reply_ids), READ_BATCH_SIZE):
                    rows = await conn.execute(query.where(MessageRow.msg_id.in_(ids)))
                    for key, payload in rows:
                        message = Msg.model_validate(payload)
                        if message.id != key:
                            raise StorageError("Unexpected SDK reply")
                        messages[key] = message
        blocks = []
        for reply in reply_ids:
            message = messages.get(reply)
            if message is None:
                continue
            text_index = 0
            for block in message.content:
                if block.type == "text":
                    blocks.append(dict(type="text", reply_id=reply, block_index=text_index, text=block.text))
                    text_index += 1
                elif block.type == "tool_result":
                    output = block.output
                    if isinstance(output, list):
                        output = "".join(b.text for b in output if b.type == "text")
                    blocks.append(dict(type="tool", reply_id=reply, tool_call_id=block.id, name=block.name,
                                       output=block.metadata.get("structured_content", output), status=block.state))
        return blocks
