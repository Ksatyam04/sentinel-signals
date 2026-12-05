"""Provision an explicit local demonstration login and native sensor profile."""

from dataclasses import asdict
from getpass import getpass
import os
import sys

from argon2 import PasswordHasher
from psycopg.types.json import Jsonb

from backend.app.compatibility import STARTING_PROFILE
from backend.app.database import configured_logins
from backend.app.store import Store
from scripts.runtime import PrerequisiteError

DEMO_EMAIL = "owner@sentinel.example.com"


def seed_workspace(conn, *, email: str, password_hash: str, name: str, role: str = "owner",
                   tenant=None):
    user = conn.execute("INSERT INTO users(email, password_hash) VALUES (%s, %s) RETURNING id",
                        (email, password_hash)).fetchone()["id"]
    if tenant is None:
        tenant = conn.execute("INSERT INTO tenants(name) VALUES (%s) RETURNING id", (name,)).fetchone()["id"]
    conn.execute("INSERT INTO memberships(tenant_id, user_id, role) VALUES (%s, %s, %s)",
                 (tenant, user, role))
    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
    profile = conn.execute("""
        INSERT INTO sentinel_profiles(tenant_id, schema_key, version, duration_seconds, channels)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, schema_key, version) DO NOTHING
        RETURNING id
    """, (tenant, STARTING_PROFILE.schema_key, STARTING_PROFILE.schema_version,
          STARTING_PROFILE.duration_seconds, Jsonb([asdict(channel) for channel in STARTING_PROFILE.channels]))).fetchone()
    return tenant, profile["id"] if profile else None


def main() -> int:
    try:
        migration, _ = configured_logins()
        store = Store(migration)
        with store.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('sentinel-demo-seed', 0))")
            if conn.execute("SELECT 1 FROM users WHERE lower(email) = %s", (DEMO_EMAIL,)).fetchone():
                print(f"The local demonstration account {DEMO_EMAIL} already exists.")
                return 0

        password = os.environ.get("SENTINEL_DEMO_PASSWORD")
        if password is None and sys.stdin.isatty():
            password = getpass("Set a private local demonstration password (12–128 characters): ")
        if password is None or not 12 <= len(password) <= 128:
            raise PrerequisiteError("Provide a 12–128 character demo password in a terminal or through SENTINEL_DEMO_PASSWORD.")
        encoded = PasswordHasher().hash(password)
        with store.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('sentinel-demo-seed', 0))")
            if not conn.execute("SELECT 1 FROM users WHERE lower(email) = %s", (DEMO_EMAIL,)).fetchone():
                seed_workspace(conn, email=DEMO_EMAIL, password_hash=encoded, name="Local demonstration")
        print(f"Local demonstration account ready. Sign in as {DEMO_EMAIL}.")
        return 0
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
    except Exception:
        print("Could not seed the local demonstration. Check the migration and local database setup.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
