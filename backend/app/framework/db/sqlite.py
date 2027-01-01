"""SQLite file storage for a single application workspace."""
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import CheckConstraint, MetaData, URL, UniqueConstraint, event, inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from .errors import DatabaseStartupError
from .schema import metadata

FORMAT_VERSION = 10


def _configure(connection, _):
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA foreign_keys")
        if cursor.fetchone() != (1,):
            raise DatabaseStartupError("SQLite foreign key enforcement unavailable")
    finally:
        cursor.close()


class _Incompatible(ValueError):
    """Only report schema names from application metadata."""


def _affinity(declaration):
    name = declaration.upper()
    if "INT" in name:
        return "INTEGER"
    if any(word in name for word in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if not name or "BLOB" in name:
        return "BLOB"
    if any(word in name for word in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def _verify(conn, schemas):
    inspector = inspect(conn)
    dialect = conn.dialect
    ddl = dialect.ddl_compiler(dialect, None)
    for schema in schemas:
        for table in schema.tables.values():
            _verify_table(inspector, table, dialect, ddl)


def _verify_table(inspector, table, dialect, ddl):
    name = table.name
    columns = {c["name"]: c for c in inspector.get_columns(name)}
    for column in table.c:
        actual = columns.get(column.name)
        if actual is None:
            raise _Incompatible(f"缺少列 {name}.{column.name}")
        if (_affinity(column.type.compile(dialect=dialect)) != _affinity(actual["type"].compile(dialect=dialect))
                or column.nullable != actual["nullable"]
                or ddl.get_column_default_string(column) != actual["default"]):
            raise _Incompatible(f"{name}.{column.name}")
    if inspector.get_pk_constraint(name)["constrained_columns"] != table.primary_key.columns.keys():
        raise _Incompatible(f"{name} primary key")
    # INTEGER PRIMARY KEY aliases rowid and needs no separate index.
    if table.autoincrement_column is not None and inspector.bind.exec_driver_sql(
        "SELECT 1 FROM pragma_index_list(?) WHERE origin='pk'", (name,)
    ).first():
        raise _Incompatible(f"{name} rowid")
    checks = {(c.name, ddl.sql_compiler.process(c.sqltext, literal_binds=True, include_table=False))
              for c in table.constraints if isinstance(c, CheckConstraint)}
    if checks != {(c["name"], c["sqltext"]) for c in inspector.get_check_constraints(name)}:
        raise _Incompatible(f"{name} check constraints")
    unique = {tuple(c.columns.keys()) for c in table.constraints if isinstance(c, UniqueConstraint)}
    if unique != {tuple(c["column_names"]) for c in inspector.get_unique_constraints(name)}:
        raise _Incompatible(f"{name} unique keys")
    foreign = {(tuple(c.columns.keys()), c.referred_table.name, tuple(e.column.name for e in c.elements),
                c.ondelete, c.onupdate) for c in table.foreign_key_constraints}
    if foreign != {(tuple(k["constrained_columns"]), k["referred_table"], tuple(k["referred_columns"]),
                    k["options"].get("ondelete"), k["options"].get("onupdate"))
                   for k in inspector.get_foreign_keys(name)}:
        raise _Incompatible(f"{name} foreign keys")
    indexes = {i["name"]: i for i in inspector.get_indexes(name)}
    for index in table.indexes:
        found = indexes.get(index.name)
        if found is None:
            raise _Incompatible(f"缺少索引 {index.name}")
        where = index.dialect_options["sqlite"]["where"]
        expected = "" if where is None else str(where.compile(
            dialect=dialect, compile_kwargs={"literal_binds": True, "include_table": False},
        ))
        predicate = str(found["dialect_options"].get("sqlite_where", ""))
        if (found["column_names"] != index.columns.keys() or bool(found["unique"]) != index.unique
                or predicate != expected):
            raise _Incompatible(index.name)


async def _initialize(engine, schemas, exists):
    async with engine.begin() as conn:
        if exists:
            version = (await conn.exec_driver_sql("PRAGMA user_version")).scalar_one()
            if version == 9:
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
                from .schema import projection_index, thinking_parts, thinking_segments
                await conn.run_sync(thinking_segments.create)
                await conn.run_sync(thinking_parts.create)
                await conn.run_sync(projection_index.create)
                await conn.exec_driver_sql("""UPDATE log_session_event SET payload =
                    json_set(payload, '$.restricted_delivery', json('true'), '$.requires_reuse', json('true'))
                    WHERE event_type='run.accepted' AND run_id IN (SELECT run_id FROM log_session_event
                    WHERE event_type='thinking.delta' AND json_extract(payload,'$.restricted_delivery')=1)""")
                await conn.exec_driver_sql(f"PRAGMA user_version={FORMAT_VERSION}")
            elif version != FORMAT_VERSION:
                raise _Incompatible(f"不支持格式号 {version}")
        else:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            for schema in schemas:
                await conn.run_sync(schema.create_all)
        await conn.run_sync(_verify, schemas)
        if not exists:
            await conn.exec_driver_sql(f"PRAGMA user_version={FORMAT_VERSION}")

    if exists:
        # Check both the file and journal directory without committing a change.
        async with engine.connect() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            await conn.exec_driver_sql(f"PRAGMA user_version={FORMAT_VERSION}")
            await conn.rollback()


@asynccontextmanager
async def sqlite_database(sdk_metadata: MetaData, path: Path):
    schemas = (sdk_metadata, metadata)
    names = [obj.name.lower() for schema in schemas for table in schema.tables.values()
             for obj in (table, *table.indexes)]
    if len(names) != len(set(names)):
        raise DatabaseStartupError("SQLite 表或索引重名，请检查 SDK 和模板定义。")

    access = f"SQLite 无法打开或写入 {str(path)!r}，请检查路径、权限和文件锁。"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        exists = path.exists()
        if exists and not path.is_file():
            raise DatabaseStartupError(access)
    except OSError:
        raise DatabaseStartupError(access) from None
    url = URL.create("sqlite+aiosqlite", database=str(path))
    engine = create_async_engine(
        url, hide_parameters=True, connect_args={"timeout": 5}, execution_options={"schema_translate_map": {"agent_app": None}},
    )
    try:
        event.listen(engine.sync_engine, "connect", _configure)
        try:
            await _initialize(engine, schemas, exists)
        except OperationalError:
            raise DatabaseStartupError(access) from None
        except DatabaseStartupError:
            raise
        except Exception as error:
            reason = str(error) if isinstance(error, _Incompatible) else "初始化失败或文件结构不兼容"
            raise DatabaseStartupError(
                f"SQLite 文件 {str(path)!r} {reason}。请停服、备份整个 .storage 目录，"
                "移开原目录后再启动以重新初始化。"
            ) from None
        yield engine, str(url)
    finally:
        await engine.dispose()
