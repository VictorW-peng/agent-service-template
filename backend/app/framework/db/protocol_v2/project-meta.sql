-- project_meta v2. Run once inside the caller's locked, approved transaction.
CREATE SCHEMA project_meta;
REVOKE ALL ON SCHEMA project_meta FROM PUBLIC;

CREATE TABLE project_meta.database_owner (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    format_version smallint NOT NULL DEFAULT 2 CHECK (format_version = 2),
    project_id text NOT NULL CHECK (project_id ~ '^[a-z][a-z0-9]*(-[a-z0-9]+)*$'),
    environment text NOT NULL CHECK (environment IN ('local','test','production')),
    instance_id text NOT NULL CHECK (instance_id <> '' AND instance_id = btrim(instance_id)),
    database_name text NOT NULL CHECK (database_name <> ''),
    database_id uuid NOT NULL UNIQUE,
    application_role name NOT NULL DEFAULT session_user,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Every domain belongs to the same application login.
CREATE TABLE project_meta.managed_domain (
    schema_name text PRIMARY KEY CHECK (schema_name ~ '^[a-z][a-z0-9_]{0,62}$'
        AND schema_name NOT IN ('project_meta','information_schema') AND schema_name !~ '^pg_'),
    database_id uuid NOT NULL REFERENCES project_meta.database_owner(database_id),
    service_id text NOT NULL CHECK (service_id IN ('java-backend','python-backend','agent')),
    domain_id text NOT NULL UNIQUE CHECK (domain_id ~ '^[a-z][a-z0-9_]*$'),
    engine text NOT NULL CHECK (engine IN ('flyway','alembic')),
    application_role name NOT NULL,
    approved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (CASE WHEN service_id = 'agent' THEN domain_id = schema_name AND domain_id <> 'application'
                ELSE domain_id = 'application' AND schema_name NOT IN ('agentscope','agent_app','light_app') END),
    CHECK ((service_id = 'java-backend') = (engine = 'flyway')),
    CHECK (service_id <> 'python-backend' OR schema_name = 'app')
);

CREATE UNIQUE INDEX one_session_owner ON project_meta.managed_domain ((true))
    WHERE domain_id IN ('application','light_app');

CREATE TABLE project_meta.revision_stream (
    schema_name text NOT NULL REFERENCES project_meta.managed_domain(schema_name),
    stream_id text NOT NULL CHECK (stream_id ~ '^[a-z][a-z0-9_]*$'),
    history_schema text NOT NULL CHECK (history_schema ~ '^[a-z][a-z0-9_]{0,62}$'
        AND history_schema NOT IN ('project_meta','information_schema') AND history_schema !~ '^pg_'),
    history_table text NOT NULL CHECK (history_table ~ '^[a-z][a-z0-9_]{0,62}$'),
    baseline text NOT NULL CHECK (baseline <> ''),
    revision text CHECK (revision <> ''),
    target text NOT NULL CHECK (target <> ''),
    requires_framework text CHECK (requires_framework <> ''),
    state text NOT NULL CHECK (state IN ('preparing','ready')),
    PRIMARY KEY (schema_name, stream_id),
    UNIQUE (history_schema, history_table),
    CHECK (state <> 'ready' OR (revision IS NOT NULL AND revision = target))
);

-- Manifest for the approved target. During preparing, revision is the last completed version.
CREATE TABLE project_meta.managed_object (
    schema_name text NOT NULL,
    stream_id text NOT NULL,
    object_name text NOT NULL CHECK (object_name <> '' AND octet_length(object_name) <= 63),
    kind text NOT NULL CHECK (kind IN ('table','partition','view','materialized_view',
        'sequence','index','type','function','constraint','trigger')),
    parent_name text NOT NULL DEFAULT '',
    PRIMARY KEY (schema_name, kind, parent_name, object_name),
    FOREIGN KEY (schema_name,stream_id)
        REFERENCES project_meta.revision_stream(schema_name,stream_id),
    CHECK ((kind IN ('constraint','trigger')) = (parent_name <> ''))
);

CREATE FUNCTION project_meta.begin_stream(
    p_schema text, p_stream text, p_history_schema text, p_history_table text,
    p_baseline text, p_from text, p_target text, p_requires text, p_objects jsonb
) RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $body$
DECLARE
    old_stream project_meta.revision_stream%ROWTYPE;
BEGIN
    IF NOT EXISTS (SELECT FROM project_meta.managed_domain d
                   WHERE d.schema_name = p_schema AND d.application_role = session_user AND current_user = session_user
                   AND (CASE d.service_id
                     WHEN 'agent' THEN p_stream = p_schema AND p_history_schema = p_schema
                          AND p_history_table = 'alembic_version'
                     WHEN 'python-backend' THEN p_history_schema = 'app'
                          AND (p_stream,p_history_table) IN (('framework','alembic_version'),
                                                             ('business','alembic_business_version'))
                     WHEN 'java-backend' THEN p_stream IN ('framework','business')
                          AND p_history_schema = 'java_' || p_stream || '_history'
                          AND p_history_table = 'flyway_schema_history' END))
       OR jsonb_typeof(p_objects) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'domain or manifest not approved';
    END IF;
    SELECT * INTO old_stream FROM project_meta.revision_stream
        WHERE schema_name = p_schema AND stream_id = p_stream FOR UPDATE;
    IF FOUND THEN
        IF old_stream.state <> 'ready' OR old_stream.revision IS DISTINCT FROM p_from
           OR old_stream.baseline IS DISTINCT FROM p_baseline
           OR old_stream.history_schema IS DISTINCT FROM p_history_schema
           OR old_stream.history_table IS DISTINCT FROM p_history_table
           OR p_from = p_target THEN
            RAISE EXCEPTION 'unexpected migration origin';
        END IF;
        UPDATE project_meta.revision_stream SET state = 'preparing', target = p_target,
            requires_framework = p_requires WHERE schema_name = p_schema AND stream_id = p_stream;
        DELETE FROM project_meta.managed_object WHERE schema_name = p_schema AND stream_id = p_stream;
    ELSE
        IF p_from IS NOT NULL THEN RAISE EXCEPTION 'unregistered origin'; END IF;
        INSERT INTO project_meta.revision_stream
            (schema_name,stream_id,history_schema,history_table,baseline,target,requires_framework,state)
            VALUES (p_schema,p_stream,p_history_schema,p_history_table,p_baseline,p_target,p_requires,'preparing');
    END IF;
    INSERT INTO project_meta.managed_object(schema_name, stream_id, object_name, kind, parent_name)
        SELECT p_schema, p_stream, x.object_name, x.kind, coalesce(x.parent_name,'')
        FROM jsonb_to_recordset(p_objects) AS x(object_name text, kind text, parent_name text);
END
$body$;

CREATE FUNCTION project_meta.finish_stream(p_schema text, p_stream text, p_target text)
RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $body$
BEGIN
    UPDATE project_meta.revision_stream s SET state = 'ready', revision = p_target
        FROM project_meta.managed_domain d
        WHERE d.schema_name = p_schema AND d.application_role = session_user AND current_user = session_user
          AND s.schema_name = d.schema_name AND s.stream_id = p_stream
          AND s.state = 'preparing' AND s.target = p_target;
    IF NOT FOUND THEN RAISE EXCEPTION 'unexpected migration completion'; END IF;
END
$body$;

-- The caller has already verified the selected service, target and schema permissions.
CREATE FUNCTION project_meta.approve_domain(
    p_schema text, p_service text, p_domain text, p_engine text
) RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $body$
DECLARE
    owner_row project_meta.database_owner%ROWTYPE;
BEGIN
    SELECT * INTO STRICT owner_row FROM project_meta.database_owner;
    IF owner_row.format_version <> 2 OR owner_row.database_name <> current_database()
       OR owner_row.application_role <> session_user OR current_user <> session_user
       OR NOT EXISTS (SELECT FROM pg_namespace WHERE nspname = 'project_meta'
                      AND nspowner = (SELECT oid FROM pg_roles WHERE rolname = session_user))
       OR p_schema IN ('java_framework_history','java_business_history')
    THEN RAISE EXCEPTION 'invalid domain or application login'; END IF;
    INSERT INTO project_meta.managed_domain
        (schema_name,database_id,service_id,domain_id,engine,application_role)
        VALUES (p_schema,owner_row.database_id,p_service,p_domain,p_engine,session_user);
END
$body$;

REVOKE ALL ON ALL TABLES IN SCHEMA project_meta FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA project_meta FROM PUBLIC;
