-- Run once with psql in a controlled DBA session. Supply the three quoted
-- variables via the deployment secret store. Never pass a clear-text password.
\set ON_ERROR_STOP on
BEGIN;
LOCK TABLE light_app.member, light_app.member_role, light_app.role, light_app.role_permission
    IN SHARE ROW EXCLUSIVE MODE;
DO $guard$
BEGIN
    IF EXISTS (SELECT FROM light_app.member) OR EXISTS (SELECT FROM light_app.member_role)
       OR NOT EXISTS (
           SELECT FROM light_app.role r JOIN light_app.role_permission p ON p.role_id = r.id
           WHERE r.id = 1 AND r.key = 'admin' AND p.code = '*:*:*'
       ) THEN
        RAISE EXCEPTION 'Expected a freshly migrated, uninitialized application';
    END IF;
END;
$guard$;

INSERT INTO light_app.member (id, username, display_name, password_hash)
VALUES (1, :'admin_username', :'admin_display_name', :'admin_password_hash');
DO $validate$
BEGIN
    IF NOT EXISTS (
        SELECT FROM light_app.member
        WHERE id = 1 AND enabled
          AND username = btrim(username) AND display_name = btrim(display_name)
          AND username !~ '^[[:space:]]*$|[<>]' AND display_name !~ '^[[:space:]]*$|[<>]'
          AND lower(username) NOT IN ('placeholder', 'change_me', 'changeme')
          AND lower(display_name) NOT IN ('placeholder', 'change_me', 'changeme')
          AND password_hash ~ '^scrypt[$]16384[$]8[$]1[$][A-Za-z0-9_-]{21}[AQgw][$][A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$'
          AND split_part(password_hash, '$', 5) !~ '^(.)\1+$'
          AND split_part(password_hash, '$', 6) !~ '^(.)\1+$'
    ) THEN
        RAISE EXCEPTION 'Expected a designated administrator and a PY1 password hash';
    END IF;
END;
$validate$;
INSERT INTO light_app.member_role (member_id, role_id) VALUES (1, 1);
SELECT setval(pg_get_serial_sequence('light_app.member', 'id'), 1, true);
COMMIT;
