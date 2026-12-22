"""Read restricted records only from the isolated application test database."""
import json

from app.framework.db.schema import audits


def audit_rows(client):
    async def read():
        async with client.app.state.business_transaction() as conn:
            rows = await conn.execute(audits.select().order_by(audits.c.id))
            return [dict(row) for row in rows.mappings()]
    return client.portal.call(read)


def tool_logs(capture, event="tool.ended"):
    return [row for record in capture.records
            if (row := json.loads(record.getMessage()))["event"] == event]
