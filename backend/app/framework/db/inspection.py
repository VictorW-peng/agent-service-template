"""Read-only database admission. No Alembic writes or tool initialisation."""
from dataclasses import dataclass
import json
import os

from sqlalchemy import text

from .catalog import META, PROTOCOL, compare, compare_meta_v1, definitions, inventory, require
from .declarations import domains
from .migrations import SCHEMAS, histories
from .privileges import required, verify_access, verify_meta_acl, verify_role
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


def check_empty_domain(name, schemas, objects, runtime, migration, strict):
    require(not objects.get(name), "Unregistered objects in selected domain")
    if name in schemas:
        owner = schemas[name]
        approved = migration or (None if strict else runtime)
        require(owner == approved if approved else owner != runtime, "Unapproved schema owner", code="permission")


async def inspect_database(conn, target, selected, business, *, runtime=None, migration=None, external=False):
    server, route = await endpoint(conn, target)
    runtime = runtime or server.login
    schemas, objects = await inventory(conn)
    strict = os.getenv("APP_ENV") == "production" or migration and migration != runtime
    if strict:
        await verify_role(conn, runtime, set(schemas.values()))
    if external:
        require(target and target.get("database_id"), "External management needs an approved target", code="target")
        for name, plan in selected.items():
            require(name in schemas, "Missing externally managed schema")
            expected = required(name, plan.structure, business)
            expected.pop("alembic_version")
            await verify_access(conn, name, runtime, expected, strict=strict, external=True)
        return Inspection(server, route, target["database_id"], {}, "external")
    if META not in schemas:
        require(not objects and schemas.keys() <= selected.keys() and not (target and target.get("database_id")),
                "Unregistered database requires independent adoption", code="target")
        check_dependencies({}, selected)
        for name in schemas:
            check_empty_domain(name, schemas, objects, runtime, migration, strict)
        return Inspection(server, route, None, {}, "empty")
    compare_meta_v1(objects.pop(META, {}), schemas[META])
    await verify_meta_acl(conn)
    owner = (await conn.execute(text("SELECT * FROM project_meta.database_owner"))).one()
    database_id = str(owner.database_id)
    require(owner.singleton and owner.format_version == 1 and owner.project_id == os.environ["PROJECT_ID"]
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
    check_dependencies(streams, selected)
    listed = {}
    for row in await conn.execute(text("SELECT * FROM project_meta.managed_object")):
        listed.setdefault((row.schema_name, row.stream_id), set()).add((row.kind, row.parent_name, row.object_name))
    current = {}
    allowed = {META, *selected, *registered}
    for name, domain in registered.items():
        require(str(domain.database_id) == database_id, "Invalid domain owner")
        if domain.service_id != "agent":
            await check_application_domain(conn, domain, streams, listed, schemas, objects, allowed)
            continue
        require(name in selected and name == domain.domain_id and domain.engine == "alembic"
                and domain.runtime_role == runtime and (not migration or migration == domain.migration_role),
                "Unapproved Agent domain or login", code="permission")
        plan = selected[name]
        roles_differ = runtime != domain.migration_role
        if strict or roles_differ:
            require(roles_differ, "Runtime role must differ from migration role", code="permission")
            await verify_role(conn, runtime, {*schemas.values(), domain.migration_role})
        if (name, name) not in streams:
            check_empty_domain(name, schemas, objects, runtime, domain.migration_role, strict)
            continue
        stream = streams[name, name]
        require(stream.history_schema == name and stream.history_table == "alembic_version"
                and stream.baseline == plan.baseline and stream.target == stream.revision,
                "Invalid domain or revision stream")
        require(schemas.get(name) == domain.migration_role, "Agent schema ownership mismatch", code="permission")
        expected = plan.at(stream.revision)
        require(listed.get((name, name), set()) == expected.keys() - history_objects(), "Invalid managed object list")
        compare(objects.get(name, {}), expected, domain.migration_role)
        versions = (await conn.scalars(text(f'SELECT version_num FROM "{name}".alembic_version'))).all()
        require(versions == [stream.revision], "Tool and registered histories disagree")
        await verify_access(conn, name, runtime, required(name, expected, business), strict=roles_differ)
        current[name] = stream.revision
    require(all(k[0] != "project_meta" and (registered[k[0]].service_id != "agent" or k[0] == k[1])
                for k in streams), "Unexpected migration stream")
    require(schemas.keys() <= allowed and objects.keys() <= allowed, "Unknown database object or schema")
    for name in selected.keys() - registered.keys():
        check_empty_domain(name, schemas, objects, runtime, migration, strict)
    state = "validated" if current == {n: p.head for n, p in selected.items()} else "upgrade_required"
    return Inspection(server, route, database_id, current, state, frozenset(registered), owner.instance_id)


async def check_application_domain(conn, domain, streams, listed, schemas, objects, allowed):
    name = domain.schema_name
    require(domain.domain_id == "application" and domain.service_id in ("python-backend", "java-backend"),
            "Unknown application registration")
    relevant = {key: row for key, row in streams.items() if key[0] == name}
    require(relevant, "Missing application migration evidence")
    if name == "public" and domain.service_id == "java-backend" and domain.engine == "flyway":
        # public is built into the database and deliberately not an ordinary empty domain.
        owner_ok = await conn.scalar(text("""
            SELECT pg_get_userbyid(n.nspowner)::text IN (:migration, 'pg_database_owner')
                   OR n.nspowner=d.datdba
            FROM pg_namespace n CROSS JOIN pg_database d
            WHERE n.nspname='public' AND d.datname=current_database()
        """), {"migration": domain.migration_role})
    else:
        owner_ok = schemas.get(name) == domain.migration_role
    require(owner_ok and all(owner == domain.migration_role for owner, _ in objects.get(name, {}).values()),
            "Application ownership mismatch", code="permission")
    expected = set()
    for key, stream in relevant.items():
        expected.update(listed.get(key, ()))
        if domain.engine == "alembic":
            require(stream.history_schema == name and stream.history_table in ("alembic_version","alembic_business_version"),
                    "Unexpected application history")
            expected.update(history_objects(stream.history_table))
        else:
            schema = stream.history_schema
            require(key[1] in {"framework", "business"} and schema == f"java_{key[1]}_history"
                    and stream.history_table == "flyway_schema_history", "Unexpected Flyway history")
            allowed.add(schema)
            actual = objects.get(schema, {})
            require(schemas.get(schema) == domain.migration_role
                    and all(owner == domain.migration_role for owner, _ in actual.values()),
                    "Flyway history ownership mismatch", code="permission")
            require(("table", "", "flyway_schema_history") in actual and all(
                k in {("table", "", "flyway_schema_history"), ("index", "", "flyway_schema_history_pk"),
                      ("constraint","flyway_schema_history","flyway_schema_history_pk"),
                      ("index","","flyway_schema_history_s_idx")} for k in actual), "Unexpected Flyway object")
    require(objects.get(name, {}).keys() == expected, "Unregistered application object")
