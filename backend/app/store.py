"""Parameterized runtime PostgreSQL transactions for the validation workbench."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.migrate import schema_path
from scripts.runtime import DATABASE, DATABASE_PORT, LOOPBACK, ROOT, DatabaseLogin, database_login, read_local_config

API_ORIGIN = "http://127.0.0.1:8103"
WEB_ORIGIN = "http://127.0.0.1:5103"
VALIDATION_KIND = "validate_dataset"


@dataclass(frozen=True)
class Store:
    login: DatabaseLogin
    schema: str = "public"
    artifacts: Path = ROOT / "data" / "uploads"

    def __post_init__(self):
        schema_path(self.schema)

    @contextmanager
    def transaction(self):
        with psycopg.connect(
            host=LOOPBACK, hostaddr=LOOPBACK, port=DATABASE_PORT, dbname=DATABASE,
            user=self.login.username, password=self.login.password, connect_timeout=5,
            sslmode="disable", row_factory=dict_row,
            options="-c statement_timeout=10000 -c lock_timeout=5000 -c client_encoding=UTF8",
        ) as conn:
            conn.execute(schema_path(self.schema))
            yield conn

    def archive_path(self, tenant: UUID, file_id: UUID) -> Path:
        return self.artifacts / str(tenant) / f"{file_id}.zip"


def development_store() -> Store:
    return Store(database_login(read_local_config(ROOT / ".env.local"), "DATABASE_URL"))


def tenant_lock(conn, tenant: UUID) -> None:
    # Event IDs must reflect commit order within each tenant for gap-free replay.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"sentinel-events:{tenant}",))


def emit(conn, tenant: UUID, topic: str, payload: dict) -> None:
    conn.execute("INSERT INTO tenant_events(tenant_id, topic, payload) VALUES (%s, %s, %s)",
                 (tenant, topic, Jsonb(payload)))


def job_event(conn, tenant: UUID, job_id: UUID, dataset_id: str, status: str) -> None:
    emit(conn, tenant, "job.updated", {
        "job_id": str(job_id), "dataset_id": str(dataset_id), "status": status,
    })
