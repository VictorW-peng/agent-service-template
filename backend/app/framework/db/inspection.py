"""Read-only database admission. No Alembic writes or tool initialisation."""
from dataclasses import dataclass
import json
import os

from sqlalchemy import text

from .catalog import META, PROTOCOL, compare, definitions, inventory, require
from .declarations import domains
from .migrations import SCHEMAS, histories
from .privileges import required, verify_access, verify_meta_acl, verify_peer_acl, verify_role, verify_schema
from .target import endpoint, unique


@dataclass(frozen=True)
class Plan:
    schema: str
    head: str
    baseline: str
    structure: dict
    directory: object
    requires: list | None

    def at(self, revision):
        return self.structure if revision == self.head else definitions(self.schema, revision, self.directory)


def plans(sdk, business):
    extensions = {d.name: d for d in domains(business)}
    for schema, head in histories(sdk, business):
        directory = PROTOCOL
        requires = None
        if schema not in (*SCHEMAS, "light_app"):
            declaration = extensions[schema]
            directory = declaration.versions.parent
            require((directory / "structure.json").is_file() and not (directory / "structure.json").is_symlink(),
                    "Business schema requires a reviewed structure.json before adoption")
            if declaration.requires_framework:
                requires = [dict(schema_name="agent_app", stream_id="agent_app",
                                 revisions=list(declaration.requires_framework))]
        manifest = json.loads((directory / "structure.json").read_text("utf-8"), object_pairs_hook=unique)
        require(schema in manifest and head == next(reversed(manifest[schema])), "Unapproved migration head")
        yield Plan(schema, head, next(iter(manifest[schema])), definitions(schema, head, directory), directory, requires)


@dataclass(frozen=True)
class Inspection:
    server: object
    route: dict
    database_id: str | None
    current: dict
    state: str
    approved: frozenset = frozenset()
    instance_id: str | None = None


def history_objects(table="alembic_version"):
    return {("table", "", table), ("constraint", table, table + "_pkc"), ("index", "", table + "_pkc")}


def dependencies(value):
    if value is None:
        return {}
    entries = json.loads(value, object_pairs_hook=unique)
    require(isinstance(entries, list) and entries, "Empty dependency declaration")
    result = {}
    for item in entries:
        require(isinstance(item, dict) and set(item) == {"schema_name", "stream_id", "revisions"},
                "Invalid revision dependency")
        key = item["schema_name"], item["stream_id"]
        versions = item["revisions"]
        require(key not in result and isinstance(versions, list) and versions and
                all(isinstance(v, str) and v and v == v.strip() for v in versions)
                and len(set(versions)) == len(versions), "Invalid dependency versions")
        result[key] = set(versions)
    return result


def _check_graph(graph, revisions):
    resolved = set()

    def visit(key, seen):
        require(key not in seen, "Cyclic revision dependencies")
        if key in resolved:
            return
        for dependency, versions in graph[key].items():
            require(dependency in revisions and revisions[dependency] in versions,
                    "Unknown or incompatible revision")
            visit(dependency, seen | {key})
        resolved.add(key)

    for key in graph:
        visit(key, set())


def check_dependencies(streams, selected):
    # Check what is installed before considering changes. Only advancing streams can
    # carry new compatibility declarations, even when the revision contains no DDL.
    graph = {key: dependencies(row.requires_framework) for key, row in streams.items()}
    revisions = {key: row.revision for key, row in streams.items()}
    _check_graph(graph, revisions)
    for name, plan in selected.items():
        key = name, name
        target = dependencies(json.dumps(plan.requires)) if plan.requires is not None else {}
        if key in graph:
            require(not graph[key] or target, "Cannot remove a registered framework dependency")
            if revisions[key] == plan.head:
                require(graph[key] == target, "Changed dependencies require a new business revision")
        graph[key], revisions[key] = target, plan.head
    _check_graph(graph, revisions)


async def check_empty_domain(conn, name, schemas, objects):
    require(not objects.get(name), "Unregistered objects in selected domain")
    if name in schemas:
        await verify_schema(conn, name, create=True)


async def inspect_database(conn, target, selected, business, *, external=False):
    server, route = await endpoint(conn, target)
    runtime = server.login
    schemas, objects = await inventory(conn)
    await verify_role(conn, runtime)
    reserved = set((target or {}).get("approved_empty_schemas", []))
    if external:
        require(target and target.get("database_id") and META in schemas,
                "External management needs a verified binding", code="target")
    if META not in schemas:
        require(not objects and schemas.keys() <= selected.keys() | reserved and not (target and target.get("database_id")),
                "Unregistered database requires independent adoption", code="target")
        check_dependencies({}, selected)
        for name in schemas:
            await check_empty_domain(conn, name, schemas, objects)
        return Inspection(server, route, None, {}, "empty")
    await verify_schema(conn, META, metadata=True)
    compare(objects.pop(META, {}), definitions(META, "2"), runtime)
    await verify_meta_acl(conn)
    owner = (await conn.execute(text("SELECT * FROM project_meta.database_owner"))).one()
    database_id = str(owner.database_id)
    require(owner.singleton and owner.format_version == 2 and owner.application_role == runtime and owner.project_id == os.environ["PROJECT_ID"]
            and owner.environment == os.getenv("APP_ENV", "local") and owner.database_name == server.database_name,
            "Database belongs to another project or environment", code="target")
    if target:
        require(target["instance_id"] == owner.instance_id and target.get("database_id", database_id) == database_id,
                "Database identity mismatch", code="target")
    registered = {row.schema_name: row for row in await conn.execute(text("SELECT * FROM project_meta.managed_domain"))}
    streams = {(row.schema_name, row.stream_id): row for row in
               await conn.execute(text("SELECT * FROM project_meta.revision_stream"))}
    require(registered and all(row.state == "ready" for row in streams.values()),
            "Unfinished registration requires controlled recovery")
    if "light_app" in selected:
        require(not any(row.domain_id == "application" for row in registered.values()), "Session owner conflict", code="target")
    if any(row.service_id == "agent" for row in registered.values()):
        require(set(SCHEMAS) <= registered.keys(), "Incomplete Agent registration")
    if external:
        require(selected.keys() <= registered.keys(), "Missing external registration", code="target")
    else:
        check_dependencies(streams, selected)
    listed = {}
    for row in await conn.execute(text("SELECT * FROM project_meta.managed_object")):
        listed.setdefault((row.schema_name, row.stream_id), set()).add((row.kind, row.parent_name, row.object_name))
    current = {}
    allowed = {META, *selected, *registered}
    for name in reserved - registered.keys():
        if name in schemas:
            await check_empty_domain(conn, name, schemas, objects)
            allowed.add(name)
    for name, domain in registered.items():
        require(domain.application_role == runtime, "Incorrect application login", code="permission")
        require(str(domain.database_id) == database_id, "Invalid domain owner")
        if domain.service_id != "agent":
            await check_application_domain(conn, domain, streams, listed, schemas, objects, allowed)
            continue
        require(name in selected and name == domain.domain_id and domain.engine == "alembic"
                and (name, name) in streams, "Unapproved Agent domain or missing stream")
        plan = selected[name]
        stream = streams[name, name]
        if external:
            await verify_schema(conn, name)
            require(stream.history_schema == name and stream.history_table == "alembic_version",
                    "Unexpected external history")
            actual = objects.get(name, {})
            require(actual.keys() == listed.get((name, name), set()) | history_objects(),
                    "Unregistered external object")
            require(all(owner == runtime for owner, _ in actual.values()),
                    "External object ownership mismatch", code="permission")
            await verify_access(conn, name, runtime, required(name, plan.structure, business), external=True)
            continue
        require(stream.history_schema == name and stream.history_table == "alembic_version"
                and stream.baseline == plan.baseline and stream.target == stream.revision,
                "Invalid domain or revision stream")
        await verify_schema(conn, name, create=stream.revision != plan.head)
        expected = plan.at(stream.revision)
        require(listed.get((name, name), set()) == expected.keys() - history_objects(), "Invalid managed object list")
        compare(objects.get(name, {}), expected, runtime)
        versions = (await conn.scalars(text(f'SELECT version_num FROM "{name}".alembic_version'))).all()
        require(versions == [stream.revision], "Tool and registered histories disagree")
        await verify_access(conn, name, runtime, required(name, expected, business))
        current[name] = stream.revision
    require(all(k[0] != "project_meta" and (registered[k[0]].service_id != "agent" or k[0] == k[1])
                for k in streams), "Unexpected migration stream")
    require(schemas.keys() <= allowed and objects.keys() <= allowed, "Unknown database object or schema")
    if external:
        return Inspection(server, route, database_id, {}, "external", frozenset(registered), owner.instance_id)
    for name in selected.keys() - registered.keys():
        await check_empty_domain(conn, name, schemas, objects)
    state = "validated" if current == {n: p.head for n, p in selected.items()} else "upgrade_required"
    return Inspection(server, route, database_id, current, state, frozenset(registered), owner.instance_id)


async def check_application_domain(conn, domain, streams, listed, schemas, objects, allowed):
    name = domain.schema_name
    require(domain.domain_id == "application" and domain.service_id in ("python-backend", "java-backend"),
            "Unknown application registration")
    relevant = {key: row for key, row in streams.items() if key[0] == name}
    require((name, "framework") in relevant, "Missing application migration evidence")
    runtime = domain.application_role
    await verify_schema(conn, name)
    require(all(owner == runtime for owner, _ in objects.get(name, {}).values()),
            "Application ownership mismatch", code="permission")
    await verify_peer_acl(conn, name, objects.get(name, {}))
    expected = set()
    for key, stream in relevant.items():
        identifier = key[1]
        require(identifier in {"framework", "business"} and stream.revision == stream.target,
                "Unexpected application stream")
        expected.update(listed.get(key, ()))
        if domain.service_id == "python-backend":
            table = "alembic_version" if identifier == "framework" else "alembic_business_version"
            require(domain.engine == "alembic" and name == "app" and stream.history_schema == name
                    and stream.history_table == table, "Unexpected application history")
            expected.update(history_objects(table))
            versions = (await conn.scalars(text(f'SELECT version_num FROM app."{table}"'))).all()
            require(versions == [stream.revision], "Application tool history mismatch")
        else:
            schema = stream.history_schema
            require(domain.engine == "flyway" and schema == f"java_{identifier}_history"
                    and stream.history_table == "flyway_schema_history", "Unexpected Flyway history")
            allowed.add(schema)
            actual = objects.get(schema, {})
            await verify_schema(conn, schema, metadata=True)
            await verify_peer_acl(conn, schema, actual)
            require(all(owner == runtime for owner, _ in actual.values()),
                    "Flyway history ownership mismatch", code="permission")
            require(actual.keys() == {("table", "", "flyway_schema_history"), ("index", "", "flyway_schema_history_pk"),
                      ("constraint","flyway_schema_history","flyway_schema_history_pk"),
                      ("index","","flyway_schema_history_s_idx")}, "Unexpected Flyway object")
            rows = (await conn.execute(text(
                f'SELECT version, success FROM "{schema}".flyway_schema_history ORDER BY installed_rank'
            ))).all()
            require(rows and all(row.success for row in rows) and rows[-1].version == stream.revision,
                    "Flyway history mismatch")
    require(objects.get(name, {}).keys() == expected, "Unregistered application object")
