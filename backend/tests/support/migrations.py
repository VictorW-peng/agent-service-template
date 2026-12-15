from contextlib import contextmanager
from io import StringIO

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.framework.agentscope.schema import sdk_schema
from app.framework.db.migrations import migration_config


def history_for(schema):
    return ScriptDirectory.from_config(migration_config(schema, sdk_schema()))


@contextmanager
def capture_ddl():
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
    )
    with Operations.context(context):
        yield output
