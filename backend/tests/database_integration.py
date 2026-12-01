"""S01 integration checks using a disposable schema and the configured runtime login."""

from uuid import uuid4

from backend.app.database import configured_logins, literal, sql
from backend.app.migrate import migrate, schema_path
from scripts.runtime import ROOT, DatabaseLogin, PrerequisiteError


SQL_FIXTURES = ROOT / "backend" / "tests" / "sql"


def verify_catalog(runtime: DatabaseLogin, schema: str) -> None:
    catalog = (SQL_FIXTURES / "s01_catalog.sql").read_text(encoding="utf-8")
    sql(runtime, f"BEGIN READ ONLY;\n{schema_path(schema)}\n{catalog}\nCOMMIT;",
        "S01 catalog and runtime privilege assertions", read_only=True)


def verify_disposable(migration: DatabaseLogin, runtime: DatabaseLogin) -> None:
    schema = f"sentinel_s01_{uuid4().hex}"
    path = schema_path(schema)
    sql(migration, rf"""
        BEGIN;
        CREATE SCHEMA "{schema}";
        SELECT format('GRANT USAGE ON SCHEMA %I TO %I', '{schema}', r.rolname)
        FROM pg_roles AS r WHERE r.rolname = {literal(runtime.username)}
        \gexec
        COMMIT;
    """, "disposable S01 schema setup")
    try:
        if migrate(migration, runtime, schema) != "created" or migrate(migration, runtime, schema) != "current":
            raise PrerequisiteError("Expected a fresh ordered migration and an idempotent rerun.")
        print("S01 clean migration applied shared core, domain schema and 0002. A rerun matched all hashes.", flush=True)
        verify_catalog(runtime, schema)

        fixtures = (SQL_FIXTURES / "s01_fixtures.sql").read_text(encoding="utf-8")
        sql(migration, f"BEGIN;\n{path}\n{fixtures}\nCOMMIT;", "S01 disposable fixture setup")
        authorization = (SQL_FIXTURES / "s01_authorization.sql").read_text(encoding="utf-8")
        sql(runtime, f"""
            BEGIN;
            {path}
            {authorization}
            COMMIT;
            BEGIN READ ONLY;
            {path}
            DO $$
            BEGIN
                IF NULLIF(current_setting('app.tenant_id', true), '') IS NOT NULL
                    OR EXISTS (SELECT FROM sentinel_assets) THEN
                    RAISE EXCEPTION 'Tenant context persisted past its transaction';
                END IF;
            END $$;
            COMMIT;
        """, "S01 role, RLS and transaction context assertions")
        verify_replay(migration, runtime, schema)
        print("S01 ordinary runtime authorization and isolation passed across 25 tenant tables.", flush=True)
    finally:
        # Only this command's UUID-named schema is ever removed.
        sql(migration, f'DROP SCHEMA "{schema}" CASCADE;', "disposable S01 schema cleanup")


def verify_replay(migration: DatabaseLogin, runtime: DatabaseLogin, schema: str) -> None:
    path = schema_path(schema)
    sql(migration, f"""
        BEGIN;
        {path}
        UPDATE memberships SET role = CASE WHEN role = 'owner' THEN 'editor' ELSE 'owner' END
        WHERE tenant_id = '20000000-0000-0000-0000-000000000001'
            AND user_id IN ('10000000-0000-0000-0000-000000000001', '10000000-0000-0000-0000-000000000002');
        COMMIT;
    """, "S01 fixture role change")
    sql(runtime, f"""
        BEGIN READ ONLY;
        {path}
        DO $$
        DECLARE
            fixture_tenant constant uuid := '20000000-0000-0000-0000-000000000001';
            fixture_actor uuid;
        BEGIN
            SELECT actor_id INTO STRICT fixture_actor FROM sentinel_authorize(repeat('1', 64), fixture_tenant, 'read');
            IF NOT EXISTS (
                SELECT FROM idempotency_records WHERE tenant_id = fixture_tenant
                    AND principal_id = fixture_actor AND operation = 'promote' AND key = 's01-replay-key'
            ) THEN
                RAISE EXCEPTION 'Replay fixture row is missing';
            END IF;
            BEGIN
                PERFORM * FROM sentinel_authorize(repeat('1', 64), fixture_tenant, 'promote',
                                                  repeat('a', 64), 's01-replay-key');
                RAISE EXCEPTION 'Replay authorization survived demotion';
            EXCEPTION WHEN insufficient_privilege THEN
                NULL;
            END;
        END $$;
        COMMIT;
    """, "S01 current-role replay assertion", read_only=True)


def main() -> None:
    migration, runtime = configured_logins()
    verify_disposable(migration, runtime)
    verify_catalog(runtime, "public")
    print("S01 read-only runtime privilege and gateway checks passed in sentinel_dev/public.", flush=True)
