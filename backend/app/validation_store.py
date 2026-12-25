"""Asset registration, archive submission and scoped validation read models."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from backend.app.experiment_config import EVALUATION_KIND, EXPERIMENT_KIND, FEATURE_KIND, INFERENCE_KIND, MONITORING_KIND
from backend.app.store import Store, VALIDATION_KIND, emit, job_event, tenant_lock

MIB = 1024 * 1024

PROFILE = """
    SELECT id, schema_key, version, duration_seconds::double precision AS duration_seconds, channels
    FROM sentinel_profiles
"""
ASSET = """
    SELECT a.id, a.identifier, a.name, COALESCE(a.location_label, '') AS location_label,
        a.profile_id, a.provenance, a.domain_notes, a.archived_at, a.created_at,
        (SELECT d.model_id FROM sentinel_deployments d
         WHERE d.tenant_id = a.tenant_id AND d.asset_id = a.id AND d.retired_at IS NULL) AS active_model_id
    FROM sentinel_assets a
"""
UNLABELED_ARCHIVE = """
    d.status = 'valid' AND d.format = 'sentinel_long_csv_zip' AND d.provenance <> 'reference_uci447'
    AND EXISTS (
        SELECT 1 FROM sentinel_cycles c WHERE (c.tenant_id, c.dataset_id) = (d.tenant_id, d.id)
    ) AND NOT EXISTS (
        SELECT 1 FROM sentinel_cycles c WHERE (c.tenant_id, c.dataset_id) = (d.tenant_id, d.id)
          AND (c.validation_status <> 'valid' OR c.metadata->'source_pump_leakage' IS DISTINCT FROM 'null'::jsonb)
    )
"""
DATASET = f"""
    SELECT id, asset_id, profile_id, name, format, status, provenance, source_sha256,
        CASE WHEN {UNLABELED_ARCHIVE} AND EXISTS (
            SELECT 1 FROM stored_files f WHERE f.tenant_id = d.tenant_id
              AND f.id = d.file_id AND f.status = 'available' AND f.mime_type = 'application/zip'
        ) THEN file_id END AS archive_file_id,
        NULLIF(validation_report, '{{}}'::jsonb) AS validation, validation_job_id, created_at,
        CASE WHEN status = 'valid' AND manifest ?& ARRAY['schema_key', 'schema_version', 'duration_seconds', 'channels']
            THEN jsonb_build_object(
                'schema_key', manifest->'schema_key', 'schema_version', manifest->'schema_version',
                'duration_seconds', manifest->'duration_seconds', 'channels', manifest->'channels'
            )
        END AS native_schema
    FROM sentinel_datasets d
"""
JOB = """
    SELECT id, kind, status, progress,
        COALESCE(progress_detail->>'stage', status) AS stage,
        COALESCE((progress_detail->>'completed_items')::int, 0) AS completed_items,
        (progress_detail->>'total_items')::int AS total_items,
        cancel_requested_at IS NOT NULL AS cancel_requested, error_code, updated_at
    FROM job_runs
"""
CYCLE = """
    SELECT id, dataset_id, source_cycle_key, validation_status, NULL::smallint AS reference_target
    FROM sentinel_cycles
"""
RELATIONS = {
    "profiles": (PROFILE, "tenant_id", "id"),
    "assets": (ASSET, "a.tenant_id", "a.id"),
    "datasets": (DATASET, "tenant_id", "id"),
    "jobs": (JOB, "tenant_id", "id"),
    "cycles": (CYCLE, "tenant_id", "id"),
}


class Problem(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def not_found() -> Problem:
    return Problem(404, "RESOURCE_NOT_FOUND", "This resource is unavailable in the workspace.")


def file_for_download(conn, tenant, file_id):
    return conn.execute(f"""
        SELECT f.mime_type, f.sha256, f.size_bytes FROM stored_files f
        WHERE f.tenant_id = %s AND f.id = %s AND f.status = 'available'
        AND (f.mime_type <> 'application/zip' OR EXISTS (
            SELECT 1 FROM sentinel_datasets d WHERE (d.tenant_id, d.file_id) = (f.tenant_id, f.id)
            AND {UNLABELED_ARCHIVE}
        ))
    """, (tenant, file_id)).fetchone()


def fetch_one(conn, tenant: UUID, relation: str, record: UUID) -> dict:
    source, scope, key = RELATIONS[relation]
    row = conn.execute(f"{source} WHERE {scope} = %s AND {key} = %s", (tenant, record)).fetchone()
    if row is None:
        raise not_found()
    return row


def fetch_page(conn, tenant: UUID, relation: str, cursor: UUID | None, limit: int,
               dataset: UUID | None = None, asset: UUID | None = None) -> dict:
    source, scope, key = RELATIONS[relation]
    conditions = [f"{scope} = %s"]
    values = [tenant]
    if cursor is not None:
        conditions.append(f"{key} > %s")
        values.append(cursor)
    if dataset is not None:
        fetch_one(conn, tenant, "datasets", dataset)
        conditions.append("dataset_id = %s")
        values.append(dataset)
    if asset is not None:
        fetch_one(conn, tenant, "assets", asset)
        conditions.append("asset_id = %s")
        values.append(asset)
    rows = conn.execute(
        f"{source} WHERE {' AND '.join(conditions)} ORDER BY {key} LIMIT %s", (*values, limit + 1)
    ).fetchall()
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def request_hash(payload: dict) -> str:
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def replay(conn, tenant: UUID, actor: UUID, operation: str, key: str, digest: str) -> dict | None:
    # All tenant event writes take this lock first. A repeated request rechecks its authorization
    # before reaching this ledger, and cannot observe half of another submission.
    tenant_lock(conn, tenant)
    existing = conn.execute("""
        SELECT request_hash, response_body FROM idempotency_records
        WHERE tenant_id = %s AND principal_id = %s AND operation = %s AND key = %s
    """, (tenant, actor, operation, key)).fetchone()
    if existing is None:
        return None
    if existing["request_hash"] != digest:
        raise Problem(409, "IDEMPOTENCY_CONFLICT", "This key already identifies a different request.")
    return existing["response_body"]


def record_submission(conn, tenant, actor, operation, key, digest, status, body) -> None:
    conn.execute("""
        INSERT INTO idempotency_records
            (tenant_id, principal_id, operation, key, request_hash, response_status, response_body, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, now() + interval '30 days')
    """, (tenant, actor, operation, key, digest, status, Jsonb(body)))


def audit(conn, tenant, actor, action, kind, record) -> None:
    conn.execute("""
        INSERT INTO audit_events(tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (tenant, actor, action, kind, record, uuid4()))


def create_asset(conn, tenant, actor, key, data) -> dict:
    operation = "create_asset"
    digest = request_hash(data)
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous

    profile_id = UUID(data["profile_id"])
    fetch_one(conn, tenant, "profiles", profile_id)
    entry = conn.execute("""
        INSERT INTO sentinel_assets
            (tenant_id, identifier, name, location_label, profile_id, provenance, domain_notes, created_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, identifier) DO NOTHING RETURNING id
    """, (tenant, data["identifier"], data["name"], data["location_label"], profile_id,
          data["provenance"], data["domain_notes"], actor)).fetchone()
    if entry is None:
        raise Problem(409, "ASSET_IDENTIFIER_EXISTS", "This asset identifier is already in use.")

    asset = fetch_one(conn, tenant, "assets", entry["id"])
    body = {name: str(value) if isinstance(value, UUID) else
            value.isoformat() if name == "created_at" else value for name, value in asset.items()}
    record_submission(conn, tenant, actor, operation, key, digest, 201, body)
    audit(conn, tenant, actor, operation, "asset", entry["id"])
    emit(conn, tenant, "asset.created", {"asset_id": str(entry["id"])})
    return body


def submit_limits(conn, tenant: UUID, asset_id: UUID, profile_id: UUID) -> int:
    asset = fetch_one(conn, tenant, "assets", asset_id)
    if asset["archived_at"] is not None or asset["profile_id"] != profile_id:
        raise Problem(409, "ASSET_PROFILE_CONFLICT", "Select an active asset with this sensor profile.")
    configured = conn.execute("SELECT max_upload_mb FROM sentinel_settings WHERE tenant_id = %s",
                              (tenant,)).fetchone()
    return (configured["max_upload_mb"] if configured else 100) * MIB


@dataclass(frozen=True)
class StagedArchive:
    id: UUID
    path: Path
    digest: str
    size: int


def stage_archive(store: Store, tenant: UUID, source: BinaryIO, limit: int) -> StagedArchive:
    record = uuid4()
    final = store.archive_path(tenant, record)
    final.parent.mkdir(parents=True, exist_ok=True)
    staged = final.with_suffix(".part")
    digest = sha256()
    size = 0
    try:
        with staged.open("xb") as handle:
            while chunk := source.read(MIB):
                size += len(chunk)
                if size > limit:
                    raise Problem(413, "UPLOAD_LIMIT", "The archive exceeds the workspace upload limit.")
                handle.write(chunk)
                digest.update(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        if not size:
            raise Problem(422, "EMPTY_ARCHIVE", "Select a nonempty ZIP archive.")
        staged.rename(final)
    finally:
        staged.unlink(missing_ok=True)
    return StagedArchive(record, final, digest.hexdigest(), size)


def submit_archive(conn, tenant, actor, key, data, archive: StagedArchive) -> tuple[dict, bool]:
    operation = "upload_dataset"
    digest = request_hash({**data, "source_sha256": archive.digest})
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous, False

    asset_id, profile_id = UUID(data["asset_id"]), UUID(data["profile_id"])
    if archive.size > submit_limits(conn, tenant, asset_id, profile_id):
        raise Problem(413, "UPLOAD_LIMIT", "The archive exceeds the workspace upload limit.")
    asset = fetch_one(conn, tenant, "assets", asset_id)
    provenance = "synthetic_demo" if asset["provenance"] == "synthetic_demo" else "user_declared"
    dataset, job = uuid4(), uuid4()
    conn.execute("""
        INSERT INTO stored_files(id, tenant_id, storage_key, sha256, mime_type, size_bytes, status, created_by)
        VALUES (%s, %s, %s, %s, 'application/zip', %s, 'quarantined', %s)
    """, (archive.id, tenant, f"{tenant}/{archive.id}.zip", archive.digest, archive.size, actor))
    conn.execute("""
        INSERT INTO job_runs(id, tenant_id, kind, payload, progress_detail, requested_by)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (job, tenant, VALIDATION_KIND, Jsonb({"dataset_id": str(dataset)}),
          Jsonb({"stage": "Awaiting validation"}), actor))
    conn.execute("""
        INSERT INTO sentinel_datasets
            (id, tenant_id, asset_id, profile_id, file_id, name, format, status, provenance,
             source_sha256, validation_job_id, created_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, 'uploaded', %s, %s, %s, %s)
    """, (dataset, tenant, asset_id, profile_id, archive.id, data["name"], data["format"],
          provenance, archive.digest, job, actor))
    body = {"job_id": str(job), "resource_id": str(dataset), "resource_type": "dataset", "status": "queued"}
    record_submission(conn, tenant, actor, operation, key, digest, 202, body)
    audit(conn, tenant, actor, operation, "dataset", dataset)
    job_event(conn, tenant, job, str(dataset), "queued")
    return body, True


def cancel_validation(conn, tenant, actor, key, job_id, reason) -> dict:
    operation = "cancel_validation"
    digest = request_hash({"job_id": str(job_id), "reason": reason})
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous
    row = conn.execute("""
        SELECT j.status, j.cancel_requested_at, COALESCE(d.id, (j.payload->>'dataset_id')::uuid) AS dataset_id
        FROM job_runs j LEFT JOIN sentinel_datasets d ON (d.tenant_id, d.validation_job_id) = (j.tenant_id, j.id)
        WHERE j.tenant_id = %s AND j.id = %s AND j.kind = ANY(%s)
          AND (j.kind <> %s OR d.id IS NOT NULL)
        FOR UPDATE OF j
    """, (tenant, job_id, [VALIDATION_KIND, FEATURE_KIND, EXPERIMENT_KIND, EVALUATION_KIND, INFERENCE_KIND,
                           MONITORING_KIND],
          VALIDATION_KIND)).fetchone()
    if row is None:
        raise not_found()
    if row["status"] in ("queued", "running") and row["cancel_requested_at"] is None:
        conn.execute("""
            UPDATE job_runs SET cancel_requested_at = clock_timestamp(), updated_at = clock_timestamp()
            WHERE tenant_id = %s AND id = %s
        """, (tenant, job_id))
        job_event(conn, tenant, job_id, row["dataset_id"], row["status"])
    body = {"job_id": str(job_id), "status": row["status"],
            "cancel_requested": row["cancel_requested_at"] is not None or row["status"] in ("queued", "running")}
    record_submission(conn, tenant, actor, operation, key, digest, 200, body)
    audit(conn, tenant, actor, operation, "job", job_id)
    return body
