"""Exact object grants and effective runtime privileges (including PUBLIC and inheritance)."""
from sqlalchemy import text

from .catalog import require
from .declarations import domains
from .permissions import REQUIRED_TABLE_PRIVILEGES, sequence_columns


def required(schema, definitions, business):
    tables = {key.split(".")[1]: privileges for key, privileges in REQUIRED_TABLE_PRIVILEGES.items()
              if key.startswith(schema + ".")}
    for domain in domains(business):
        if domain.name == schema:
            tables.update({key: grant.privileges for key, grant in domain.grants.items()})
    tables["alembic_version"] = ("SELECT",)
    sequences = set(sequence_columns(business))
    result = {}
    for (kind, _, name), detail in definitions.items():
        if kind == "table":
            result[name] = set(tables.get(name, ()))
        if kind == "sequence":
            result[name] = {"USAGE"} if tuple(detail[-2:]) in sequences else set()
    return result


async def verify_role(conn, role):
    require(await conn.scalar(text("""
        SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
          AND has_database_privilege(oid,current_database(),'CONNECT')
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
        FROM pg_roles r WHERE rolname=:role
    """), {"role": role}), "Unsafe application login", code="permission")


async def verify_schema(conn, schema, *, create=False, metadata=False):
    row = (await conn.execute(text("""
        SELECT pg_get_userbyid(n.nspowner) = session_user AS owned,
               n.nspowner=d.datdba OR pg_get_userbyid(n.nspowner)='pg_database_owner' AS provisioned,
               has_schema_privilege(n.oid,'USAGE') AS usable,
               has_schema_privilege(n.oid,'CREATE') AS writable
          FROM pg_namespace n CROSS JOIN pg_database d
         WHERE n.nspname=:schema AND d.datname=current_database()
    """), {"schema": schema})).one_or_none()
    require(row and (row.owned or row.provisioned and not metadata) and row.usable
            and (not create or row.writable), "Schema owner or privileges mismatch", code="permission")


async def verify_access(conn, schema, role, expected, *, external=False):
    require(await conn.scalar(text("SELECT has_schema_privilege(CAST(:role AS name),:s,'USAGE')"),
                              {"role": role, "s": schema}), "Missing schema access", code="permission")
    rows = await conn.execute(text("""
        SELECT c.relname, c.relowner=r.oid AS owned,
            CASE WHEN c.relkind='S' THEN
                ARRAY(SELECT p FROM unnest(ARRAY['USAGE','SELECT','UPDATE']) p
                      WHERE has_sequence_privilege(r.oid,c.oid,p))
            ELSE ARRAY(SELECT p FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','REFERENCES','TRIGGER','TRUNCATE']) p
                      WHERE has_table_privilege(r.oid,c.oid,p)) END AS rights,
            EXISTS (SELECT FROM aclexplode(c.relacl) acl WHERE acl.grantee NOT IN (c.relowner,r.oid)
                    OR acl.grantee=r.oid AND acl.is_grantable) AS unsafe_acl,
            EXISTS (SELECT FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL) AS column_acl
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace CROSS JOIN pg_roles r
        WHERE n.nspname=:s AND r.rolname=:role AND c.relkind IN ('r','S','p')
    """), {"role": role, "s": schema})
    found = {}
    for row in rows:
        require(not row.unsafe_acl and not row.column_acl, "Unexpected grant to another role", code="permission")
        if external and row.relname not in expected:
            continue
        require(row.owned and row.relname in expected and expected[row.relname] <= set(row.rights),
                "Object ownership or privileges mismatch", code="permission")
        found[row.relname] = expected[row.relname]
    require(found == expected, "Runtime privileges do not match the approved objects", code="permission")


async def verify_peer_acl(conn, schema, objects):
    # Peer table grants are checked against the common login. Extension relations
    # in public do not belong to the peer's registered object inventory.
    names = [name for kind, _, name in objects
             if kind in {"table", "partition", "sequence", "view", "materialized_view"}]
    require(not await conn.scalar(text("""
        SELECT EXISTS (
            SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=:schema AND c.relname=ANY(CAST(:names AS text[]))
              AND (EXISTS (SELECT FROM aclexplode(c.relacl) a WHERE a.grantee<>c.relowner)
                   OR EXISTS (SELECT FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL))
        )
    """), {"schema": schema, "names": names}), "Unexpected peer grants", code="permission")


async def verify_meta_acl(conn):
    require(not await conn.scalar(text("""
        SELECT EXISTS (
            SELECT FROM pg_namespace n, LATERAL aclexplode(coalesce(n.nspacl,acldefault('n',n.nspowner))) a
            WHERE n.nspname='project_meta' AND a.grantee<>n.nspowner

        ) OR EXISTS (
            SELECT FROM pg_proc p, LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
            WHERE p.pronamespace='project_meta'::regnamespace AND a.grantee<>p.proowner
        ) OR EXISTS (
            SELECT FROM pg_proc p WHERE p.pronamespace='project_meta'::regnamespace AND
                (p.prokind<>'f' OR p.proisstrict OR p.provolatile<>'v' OR p.proparallel<>'u'
                 OR p.proleakproof OR p.proretset OR p.pronargdefaults<>0 OR p.provariadic<>0
                 OR NOT has_function_privilege(p.oid,'EXECUTE'))
        ) OR EXISTS (
            SELECT FROM pg_class c, LATERAL aclexplode(c.relacl) a
            WHERE c.relnamespace='project_meta'::regnamespace AND a.grantee<>c.relowner

        ) OR EXISTS (
            SELECT FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
            WHERE c.relnamespace='project_meta'::regnamespace AND a.attacl IS NOT NULL
        )
    """)), "Unsafe project metadata grants", code="permission")
