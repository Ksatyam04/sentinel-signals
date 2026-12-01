-- Run with the runtime login, in a read-only transaction in each target schema.
DO $$
DECLARE
    rel text;
    rel_id regclass;
BEGIN
    IF current_user <> session_user OR EXISTS (
        SELECT FROM pg_roles WHERE rolname = session_user AND (rolsuper OR rolbypassrls)
    ) OR has_schema_privilege(current_schema(), 'CREATE') THEN
        RAISE EXCEPTION 'Expected an isolated ordinary runtime login';
    END IF;

    FOREACH rel IN ARRAY ARRAY[
        'tenants', 'users', 'memberships', 'auth_sessions', 'preauth_csrf', 'sentinel_schema_migrations'
    ] LOOP
        rel_id := to_regclass(rel);
        IF rel_id IS NULL OR has_any_column_privilege(rel_id, 'SELECT, INSERT, UPDATE, REFERENCES')
            OR has_table_privilege(rel_id, 'DELETE, TRUNCATE, TRIGGER') THEN
            RAISE EXCEPTION 'Identity and migration tables must be private';
        END IF;
    END LOOP;

    IF (
        SELECT count(*) FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = current_schema() AND c.relkind = 'r' AND c.relrowsecurity AND c.relforcerowsecurity
            AND NOT pg_has_role(session_user, c.relowner, 'MEMBER')
            AND has_table_privilege(c.oid, 'SELECT') AND has_table_privilege(c.oid, 'INSERT')
            AND NOT has_table_privilege(c.oid, 'DELETE, TRUNCATE, TRIGGER')
    ) <> 25 THEN
        RAISE EXCEPTION 'Expected 25 RLS tables with limited runtime grants';
    END IF;

    IF NOT has_sequence_privilege('tenant_events_id_seq', 'USAGE')
        OR has_sequence_privilege('tenant_events_id_seq', 'UPDATE')
        OR has_table_privilege('sentinel_evaluation_exposures', 'UPDATE')
        OR has_table_privilege('audit_events', 'UPDATE')
        OR NOT EXISTS (
            SELECT FROM pg_proc AS p
            WHERE p.oid = 'sentinel_authorize(text, uuid, text, text, text)'::regprocedure
                AND p.prosecdef AND NOT pg_has_role(session_user, p.proowner, 'MEMBER')
                AND has_function_privilege(p.oid, 'EXECUTE')
                AND NOT EXISTS (SELECT FROM aclexplode(p.proacl) AS acl WHERE acl.grantee = 0)
        ) THEN
        RAISE EXCEPTION 'Expected private authorization gate and append-only grants';
    END IF;

    BEGIN
        PERFORM * FROM sentinel_authorize(NULL, NULL, 'read');
        RAISE EXCEPTION 'Expected the gateway to reject a missing session';
    EXCEPTION WHEN SQLSTATE '28000' THEN
        NULL;
    END;
END $$;
