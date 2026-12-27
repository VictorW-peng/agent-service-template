-- One-time pre-link in a controlled psql session. Do not echo the subject.
\set ON_ERROR_STOP on
BEGIN;
LOCK TABLE light_app.member, light_app.member_role, light_app.role,
           light_app.role_permission, light_app.xinjing_identity IN SHARE ROW EXCLUSIVE MODE;
INSERT INTO light_app.xinjing_identity (issuer, subject, first_seen_at, member_id)
SELECT 'xinjing', :'admin_subject', CURRENT_TIMESTAMP, m.id
FROM light_app.member m
JOIN light_app.member_role mr ON mr.member_id = m.id
JOIN light_app.role r ON r.id = mr.role_id
JOIN light_app.role_permission rp ON rp.role_id = r.id
WHERE m.id = 1 AND m.enabled AND m.username = :'admin_username'
  AND r.id = 1 AND r.key = 'admin' AND rp.code = '*:*:*'
  -- The application database is UTF8. PostgreSQL text excludes NUL. Compare only,
  -- never trim the inserted value. Match Python str.isspace() regardless of locale.
  AND octet_length(:'admin_subject') BETWEEN 1 AND 1024
  AND :'admin_subject' COLLATE "C" = btrim(:'admin_subject',
      U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680' ||
      U&'\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000')
  AND NOT EXISTS (SELECT FROM light_app.xinjing_identity
                  WHERE member_id = 1 OR (issuer = 'xinjing' AND subject = :'admin_subject'))
  AND NOT EXISTS (SELECT FROM light_app.member_role WHERE role_id = 1 AND member_id <> 1)
RETURNING id AS linked_identity_id \gset
INSERT INTO light_app.application_audit
    (occurred_at, request_id, app_id, environment, action, status, target_id, changes)
VALUES (CURRENT_TIMESTAMP, gen_random_uuid()::text, :'app_id', :'environment',
        'xinjingAdminLink', 200, 1, json_build_object('identity_id', :linked_identity_id));
COMMIT;
