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


async def verify_role(conn, role, owners):
    result = (await conn.execute(text("""
        SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
          AND NOT has_database_privilege(oid,current_database(),'CREATE')
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
          AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname !~ '^pg_'
                          AND has_schema_privilege(r.oid,oid,'CREATE'))
        FROM pg_roles r WHERE rolname=:role
    """), {"role": role})).scalar()
    require(result and role not in owners, "Runtime login has unsafe privileges", code="permission")


async def verify_access(conn, schema, role, expected, *, strict, external=False):
    if not strict and not external:
        return  # The sole development login owns these objects.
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
        if external and row.relname not in expected:
            continue
        require(not row.unsafe_acl and not row.column_acl, "Unexpected grant to another role", code="permission")
        granted = set(row.rights)
        if external and not strict and row.owned:
            # An externally provisioned development owner necessarily has more than runtime CRUD.
            granted &= expected[row.relname]
        found[row.relname] = granted
    require(found == expected, "Runtime privileges do not match the approved objects", code="permission")


async def verify_meta_acl(conn):
    require(not await conn.scalar(text("""
        SELECT EXISTS (
            SELECT FROM pg_namespace n, LATERAL aclexplode(coalesce(n.nspacl,acldefault('n',n.nspowner))) a
            WHERE n.nspname='project_meta' AND a.grantee<>n.nspowner
              AND (a.grantee=0 OR a.is_grantable OR a.privilege_type<>'USAGE')
        ) OR EXISTS (
            SELECT FROM pg_proc p, LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
            WHERE p.pronamespace='project_meta'::regnamespace AND a.grantee<>p.proowner
              AND (a.grantee=0 OR a.is_grantable OR p.proname='approve_domain'
                   OR NOT EXISTS (SELECT FROM project_meta.managed_domain WHERE migration_role=pg_get_userbyid(a.grantee)))
        ) OR EXISTS (
            SELECT FROM pg_class c, LATERAL aclexplode(c.relacl) a
            WHERE c.relnamespace='project_meta'::regnamespace AND a.grantee<>c.relowner
              AND (a.grantee=0 OR a.is_grantable OR a.privilege_type<>'SELECT')
        ) OR EXISTS (
            SELECT FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
            WHERE c.relnamespace='project_meta'::regnamespace AND a.attacl IS NOT NULL
        )
    """)), "Unsafe project metadata grants", code="permission")
