"""Apply and verify the versioned Sentinel PostgreSQL schema."""

from hashlib import sha256
import re
import sys

from backend.app.database import configured_logins, literal, sql
from scripts.runtime import DATABASE, DATABASE_PORT, RECOVERY_RESTORE_DATABASE, ROOT, DatabaseLogin, PrerequisiteError


SHARED = "shared/core.sql"
DOMAIN = "schema.sql"
AUTHORIZATION = "migrations/0002_tenant_authorization.sql"
VALIDATION = "migrations/0003_validation_workbench.sql"
REGISTRY = "migrations/0004_frozen_registry.sql"
INFERENCE = "migrations/0005_local_inference.sql"
REVIEW = "migrations/0006_annotation_review.sql"
MONITORING = "migrations/0007_monitoring.sql"
MIGRATION_SOURCES = (SHARED, DOMAIN, AUTHORIZATION, VALIDATION, REGISTRY, INFERENCE, REVIEW, MONITORING)


def migration_source(name: str) -> str:
    # Hash the repository text consistently across Git checkout line endings.
    return (ROOT / name).read_text(encoding="utf-8")


def migration_sha256(name: str) -> str:
    return sha256(migration_source(name).encode("utf-8")).hexdigest()


def baseline_body(name: str) -> str:
    # Preserve the shared files and let the runner own the encompassing transaction.
    source = migration_source(name)
    match = re.fullmatch(r"(.*?)^BEGIN;[ \t]*\n(.*?)^COMMIT;[ \t]*\n?", source, re.S | re.M)
    if not match:
        raise PrerequisiteError(f"Unexpected transaction wrapper in {name}.")
    return match[1] + match[2]


def schema_path(schema: str) -> str:
    if schema != "public" and not re.fullmatch(r"sentinel_s(?:0[146789]|1[01])_[0-9a-f]{32}", schema):
        raise PrerequisiteError("Invalid Sentinel migration schema.")
    return f'SET LOCAL search_path TO "{schema}", pg_temp;'


def migrate(migration: DatabaseLogin, runtime: DatabaseLogin, schema: str = "public") -> str:
    target = (migration.database, migration.port)
    normal = target == (DATABASE, DATABASE_PORT)
    disposable = (re.fullmatch(r"sentinel_s11_[0-9a-f]{32}", schema) is not None
                  and target == (RECOVERY_RESTORE_DATABASE, DATABASE_PORT))
    if target != (runtime.database, runtime.port) or not (normal or disposable):
        raise PrerequisiteError("Migration and runtime must refer to the same approved database target.")
    shared_hash = migration_sha256(SHARED)
    domain_hash = migration_sha256(DOMAIN)
    auth_hash = migration_sha256(AUTHORIZATION)
    validation_hash = migration_sha256(VALIDATION)
    registry_hash = migration_sha256(REGISTRY)
    inference_hash = migration_sha256(INFERENCE)
    review_hash = migration_sha256(REVIEW)
    monitoring_hash = migration_sha256(MONITORING)
    return sql(migration, rf"""
        BEGIN;
        {schema_path(schema)}
        DO $$
        BEGIN
            IF current_database() <> {literal(migration.database)} OR inet_server_port() <> {migration.port}
                OR current_schema() <> {literal(schema)}
                OR current_setting('server_version_num')::int NOT BETWEEN 170000 AND 179999 THEN
                RAISE EXCEPTION 'Unexpected migration target' USING ERRCODE = '3F000';
            END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended('sentinel-migrations:' || current_schema(), 0));
            PERFORM set_config('sentinel.migration_runtime', {literal(runtime.username)}, true);
            IF NOT EXISTS (
                SELECT FROM pg_roles AS r
                WHERE r.rolname = current_setting('sentinel.migration_runtime')
                    AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole
                                             OR r.rolreplication OR r.rolcreatedb)
                    AND NOT pg_has_role(r.oid, (SELECT oid FROM pg_roles WHERE rolname = current_user), 'MEMBER')
                    AND has_schema_privilege(r.oid, current_schema(), 'USAGE')
                    AND NOT has_schema_privilege(r.oid, current_schema(), 'CREATE')
            ) THEN
                RAISE EXCEPTION 'Runtime login lacks isolation from migration owner' USING ERRCODE = '42501';
            END IF;
        END $$;
        CREATE TABLE IF NOT EXISTS sentinel_schema_migrations (
            version text PRIMARY KEY,
            sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{{64}}$'),
            applied_at timestamptz NOT NULL DEFAULT now()
        );
        REVOKE ALL ON sentinel_schema_migrations FROM PUBLIC;

        SELECT EXISTS (SELECT FROM sentinel_schema_migrations WHERE version = '0002') AS installed,
               EXISTS (SELECT FROM sentinel_schema_migrations WHERE version = '0003') AS validation_installed,
               EXISTS (SELECT FROM sentinel_schema_migrations WHERE version = '0004') AS registry_installed,
               EXISTS (SELECT FROM sentinel_schema_migrations WHERE version = '0005') AS inference_installed,
               EXISTS (SELECT FROM sentinel_schema_migrations WHERE version = '0006') AS review_installed,
               EXISTS (SELECT FROM sentinel_schema_migrations WHERE version = '0007') AS monitoring_installed,
               to_regclass('portfolio_schema_migrations') IS NOT NULL AS has_baseline
        \gset
        \if :installed
            DO $$
            BEGIN
                IF (SELECT count(*) FROM sentinel_schema_migrations WHERE version NOT IN ('0003', '0004', '0005', '0006', '0007')) <> 3 OR
                    (SELECT sha256 FROM sentinel_schema_migrations WHERE version = '0001-shared')
                        IS DISTINCT FROM '{shared_hash}' OR
                    (SELECT sha256 FROM sentinel_schema_migrations WHERE version = '0001-domain')
                        IS DISTINCT FROM '{domain_hash}' OR
                    (SELECT sha256 FROM sentinel_schema_migrations WHERE version = '0002')
                        IS DISTINCT FROM '{auth_hash}' THEN
                    RAISE EXCEPTION 'Sentinel migration checksum or history mismatch' USING ERRCODE = 'P0001';
                END IF;
            END $$;
            \set result 'upgraded'
        \else
            \if :has_baseline
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT FROM portfolio_schema_migrations
                        WHERE revision = 'shared-domain-v1' AND shared_sha256 = '{shared_hash}'
                          AND domain_sha256 = '{domain_hash}'
                    ) THEN
                        RAISE EXCEPTION 'Existing baseline does not match the repository' USING ERRCODE = 'P0001';
                    END IF;
                END $$;
                \set result 'adopted'
            \else
                {baseline_body(SHARED)}
                {baseline_body(DOMAIN)}
                \set result 'created'
            \endif
            {migration_source(AUTHORIZATION)}
            INSERT INTO sentinel_schema_migrations(version, sha256) VALUES
                ('0001-shared', '{shared_hash}'), ('0001-domain', '{domain_hash}'), ('0002', '{auth_hash}');
        \endif
        \if :validation_installed
            DO $$
            BEGIN
                IF (SELECT sha256 FROM sentinel_schema_migrations WHERE version = '0003')
                   IS DISTINCT FROM '{validation_hash}' THEN
                    RAISE EXCEPTION 'Sentinel migration checksum mismatch' USING ERRCODE = 'P0001';
                END IF;
            END $$;
            \set result 'current'
        \else
            {migration_source(VALIDATION)}
            INSERT INTO sentinel_schema_migrations(version, sha256) VALUES ('0003', '{validation_hash}');
        \endif
        \if :registry_installed
            DO $$
            BEGIN
                IF (SELECT sha256 FROM sentinel_schema_migrations WHERE version = '0004')
                   IS DISTINCT FROM '{registry_hash}' THEN
                    RAISE EXCEPTION 'Sentinel migration checksum mismatch' USING ERRCODE = 'P0001';
                END IF;
            END $$;
        \else
            {migration_source(REGISTRY)}
            INSERT INTO sentinel_schema_migrations(version, sha256) VALUES ('0004', '{registry_hash}');
            \if :validation_installed
                \set result 'upgraded'
            \endif
        \endif
        \if :inference_installed
            DO $$
            BEGIN
                IF (SELECT sha256 FROM sentinel_schema_migrations WHERE version = '0005')
                   IS DISTINCT FROM '{inference_hash}' THEN
                    RAISE EXCEPTION 'Sentinel migration checksum mismatch' USING ERRCODE = 'P0001';
                END IF;
            END $$;
        \else
            {migration_source(INFERENCE)}
            INSERT INTO sentinel_schema_migrations(version, sha256) VALUES ('0005', '{inference_hash}');
            \if :registry_installed
                \set result 'upgraded'
            \endif
        \endif
        \if :review_installed
            DO $$
            BEGIN
                IF (SELECT sha256 FROM sentinel_schema_migrations WHERE version = '0006')
                   IS DISTINCT FROM '{review_hash}' THEN
                    RAISE EXCEPTION 'Sentinel migration checksum mismatch' USING ERRCODE = 'P0001';
                END IF;
            END $$;
        \else
            {migration_source(REVIEW)}
            INSERT INTO sentinel_schema_migrations(version, sha256) VALUES ('0006', '{review_hash}');
            \if :inference_installed
                \set result 'upgraded'
            \endif
        \endif
        \if :monitoring_installed
            DO $$
            BEGIN
                IF (SELECT sha256 FROM sentinel_schema_migrations WHERE version = '0007')
                   IS DISTINCT FROM '{monitoring_hash}' THEN
                    RAISE EXCEPTION 'Sentinel migration checksum mismatch' USING ERRCODE = 'P0001';
                END IF;
            END $$;
        \else
            {migration_source(MONITORING)}
            INSERT INTO sentinel_schema_migrations(version, sha256) VALUES ('0007', '{monitoring_hash}');
            \if :review_installed
                \set result 'upgraded'
            \endif
        \endif
        SELECT :'result';
        COMMIT;
    """, "Sentinel schema migration")


def main() -> int:
    try:
        if sys.argv[1:]:
            raise PrerequisiteError("Run migrate without arguments to use the configured local database.")
        result = migrate(*configured_logins())
        message = {
            "adopted": "Verified baseline hashes in sentinel_dev and applied migrations through 0007.",
            "created": "Applied shared/core.sql, schema.sql and migrations through 0007 to sentinel_dev.",
            "upgraded": "Applied pending migrations through 0007 to sentinel_dev.",
            "current": "Sentinel schema is current through migration 0007. Recorded hashes match.",
        }
        if result not in message:
            raise PrerequisiteError("Could not determine the Sentinel migration result.")
        print(message[result])
        return 0
    except (OSError, UnicodeError):
        print("Could not read a Sentinel migration source file.", file=sys.stderr)
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
