"""Run the local validation and development queues under bounded leases."""

from collections import deque
from dataclasses import asdict, dataclass
import json
import os
import subprocess
import sys
from tempfile import TemporaryFile
from time import monotonic, sleep
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from backend.app.compatibility import Channel, SensorSchema, hydraulic_findings
from backend.app.store import Store, VALIDATION_KIND, development_store, job_event, tenant_lock
from backend.app.validation_store import MIB
from scripts.runtime import ROOT

LEASE_SECONDS = 30
HEARTBEAT_SECONDS = 5


@dataclass(frozen=True)
class Lease:
    tenant: UUID
    job: UUID
    dataset: UUID
    file: UUID
    token: UUID
    digest: str
    archive_format: str
    max_archive: int
    max_expanded: int
    max_seconds: int
    profile: SensorSchema


def scope(conn, tenant):
    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))


def claim(store: Store, tenant: UUID, worker_id: str) -> Lease | None:
    with store.transaction() as conn:
        scope(conn, tenant)
        tenant_lock(conn, tenant)
        job = conn.execute("""
            SELECT j.id, j.status, j.attempt_count, j.max_attempts, j.lease_token, j.cancel_requested_at,
                   d.id AS dataset, d.file_id, d.source_sha256, d.format, p.schema_key, p.version,
                   p.duration_seconds, p.channels,
                   COALESCE(s.max_upload_mb, 100) AS max_archive,
                   COALESCE(s.max_expanded_mb, 2048) AS max_expanded,
                   COALESCE(s.max_job_seconds, 600) AS max_seconds
            FROM job_runs j
            JOIN sentinel_datasets d ON (d.tenant_id, d.validation_job_id) = (j.tenant_id, j.id)
            JOIN sentinel_profiles p ON (p.tenant_id, p.id) = (d.tenant_id, d.profile_id)
            LEFT JOIN sentinel_settings s ON s.tenant_id = j.tenant_id
            WHERE j.tenant_id = %s AND j.kind = %s AND (
                (j.status = 'queued' AND j.available_at <= clock_timestamp()) OR
                (j.status = 'running' AND j.lease_expires_at <= clock_timestamp()))
            ORDER BY j.available_at, j.created_at, j.id LIMIT 1
            FOR UPDATE OF j SKIP LOCKED
        """, (tenant, VALIDATION_KIND)).fetchone()
        if job is None:
            return None
        if job["status"] == "running":
            finish_attempt(conn, tenant, job["id"], job["lease_token"], "lease_expired", "LEASE_EXPIRED")
        if job["cancel_requested_at"] is not None:
            transition(conn, tenant, job["id"], job["dataset"], "cancelled")
            return None
        if job["attempt_count"] >= job["max_attempts"]:
            transition(conn, tenant, job["id"], job["dataset"], "dead_letter", "LEASE_EXPIRED")
            return None

        token = uuid4()
        attempt = conn.execute("""
            UPDATE job_runs
            SET status = 'running', progress = 0, progress_detail = %s, attempt_count = attempt_count + 1,
                lease_token = %s, lease_expires_at = clock_timestamp() + make_interval(secs => %s),
                error_code = NULL, updated_at = clock_timestamp()
            WHERE tenant_id = %s AND id = %s RETURNING attempt_count
        """, (Jsonb({"stage": "Checking archive and native samples"}), token, LEASE_SECONDS,
              tenant, job["id"])).fetchone()["attempt_count"]
        conn.execute("""
            INSERT INTO job_attempts(tenant_id, job_id, attempt_no, lease_token, worker_id)
            VALUES (%s, %s, %s, %s, %s)
        """, (tenant, job["id"], attempt, token, worker_id))
        conn.execute("UPDATE sentinel_datasets SET status = 'validating' WHERE tenant_id = %s AND id = %s",
                     (tenant, job["dataset"]))
        job_event(conn, tenant, job["id"], job["dataset"], "running")
        profile = SensorSchema(job["schema_key"], job["version"], job["duration_seconds"],
                               tuple(Channel(**channel) for channel in job["channels"]))
        return Lease(tenant, job["id"], job["dataset"], job["file_id"], token,
                     job["source_sha256"], job["format"], job["max_archive"] * MIB,
                     job["max_expanded"] * MIB, job["max_seconds"], profile)


def finish_attempt(conn, tenant, job, token, outcome, error=None):
    conn.execute("""
        UPDATE job_attempts SET outcome = %s, error_code = %s, finished_at = clock_timestamp()
        WHERE tenant_id = %s AND job_id = %s AND lease_token = %s AND outcome IS NULL
    """, (outcome, error, tenant, job, token))


def transition(conn, tenant, job, dataset, status, error=None, report=None):
    stages = {
        "succeeded": "Validation complete", "failed": "Archive quarantined",
        "cancelled": "Validation cancelled", "dead_letter": "Validation could not finish",
        "queued": "Waiting to retry validation",
    }
    detail = {"stage": stages[status]}
    if report is not None:
        count = report["accepted_cycles"] + report["quarantined_cycles"]
        if status == "succeeded":
            detail.update(completed_items=count, total_items=count)
    conn.execute("""
        UPDATE job_runs
        SET status = %s, progress = %s, progress_detail = %s, error_code = %s,
            result = %s, lease_token = NULL, lease_expires_at = NULL, updated_at = clock_timestamp(),
            available_at = CASE WHEN %s = 'queued' THEN clock_timestamp() + interval '2 seconds' ELSE available_at END
        WHERE tenant_id = %s AND id = %s
    """, (status, 100 if status == "succeeded" else 0, Jsonb(detail), error,
          Jsonb({"dataset_id": str(dataset), "validation": report}) if report is not None else None,
          status, tenant, job))
    dataset_status = {
        "succeeded": "valid", "failed": "quarantined", "dead_letter": "invalid",
        "queued": "uploaded", "cancelled": "invalid",
    }[status]
    conn.execute("""
        UPDATE sentinel_datasets
        SET status = %s, validation_report = %s WHERE tenant_id = %s AND id = %s
    """, (dataset_status, Jsonb(report or {}), tenant, dataset))
    job_event(conn, tenant, job, dataset, status)


def heartbeat(store, lease):
    with store.transaction() as conn:
        scope(conn, lease.tenant)
        row = conn.execute("""
            UPDATE job_runs SET lease_expires_at = clock_timestamp() + make_interval(secs => %s)
            WHERE tenant_id = %s AND id = %s AND status = 'running'
              AND lease_token = %s AND lease_expires_at > clock_timestamp()
            RETURNING cancel_requested_at
        """, (LEASE_SECONDS, lease.tenant, lease.job, lease.token)).fetchone()
    if row is None:
        return "lost"
    return "cancelled" if row["cancel_requested_at"] is not None else "owned"


def parsed_finding(code, message):
    return {"code": code, "message": message, "severity": "warning", "cycle_key": None, "sensor_id": None}


def check_profile(output, profile):
    parsed = output.get("parsed")
    if parsed is None:
        return output
    native = parsed["schema"]
    actual = SensorSchema(native["schema_key"], native["schema_version"], native["duration_seconds"],
                          tuple(Channel(**channel) for channel in native["channels"]))
    findings = hydraulic_findings(profile)
    if not findings:
        findings = hydraulic_findings(actual, tuple(channel.sensor_id for channel in profile.channels))
    return {"findings": [asdict(finding) for finding in findings]} if findings else output


def save_validation(conn, lease, output):
    parsed = output.get("parsed")
    if parsed is None:
        findings = output["findings"]
        known_cycles = {finding["cycle_key"] for finding in findings if finding["cycle_key"] is not None}
        rows = [(lease.tenant, lease.dataset, key, Jsonb({"source_cycle_key": key}), "quarantined",
                 Jsonb([finding for finding in findings if finding["cycle_key"] == key]), Jsonb({}))
                for key in sorted(known_cycles)]
        report = {"accepted_cycles": 0, "quarantined_cycles": len(rows), "findings": findings,
                  "schema_compatible": False}
        status, error = "failed", findings[0]["code"]
    else:
        manifest = {**parsed["schema"], "provenance": parsed["provenance"], "domain_notes": parsed["domain_notes"]}
        provenance = conn.execute("""
            UPDATE sentinel_datasets SET manifest = %s,
                provenance = CASE WHEN %s = 'synthetic_demo' THEN 'synthetic_demo' ELSE provenance END
            WHERE tenant_id = %s AND id = %s RETURNING provenance
        """, (Jsonb(manifest), parsed["provenance"], lease.tenant, lease.dataset)).fetchone()["provenance"]
        conn.execute("UPDATE stored_files SET status = 'available' WHERE tenant_id = %s AND id = %s",
                     (lease.tenant, lease.file))
        rows = [(lease.tenant, lease.dataset, cycle["source_cycle_key"],
                 Jsonb({"source_cycle_key": cycle["source_cycle_key"]}), "valid", Jsonb([]),
                 Jsonb({"source_pump_leakage": cycle["source_pump_leakage"], "uci": cycle["uci_metadata"]}))
                for cycle in parsed["cycles"]]
        warning = (parsed_finding("SYNTHETIC_DATA", "Synthetic cycles are for simulation only.")
                   if provenance == "synthetic_demo" else
                   parsed_finding("UNVERIFIED_DOMAIN", "The native schema matches. The physical domain is user declared."))
        report = {"accepted_cycles": len(rows), "quarantined_cycles": 0, "findings": [warning],
                  "schema_compatible": True}
        status, error = "succeeded", None
    with conn.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO sentinel_cycles
                (tenant_id, dataset_id, source_cycle_key, raw_locator, validation_status, findings, metadata)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, rows)
    return status, error, report


def publish(store, lease, output=None, technical_error=None) -> bool:
    with store.transaction() as conn:
        scope(conn, lease.tenant)
        tenant_lock(conn, lease.tenant)
        job = conn.execute("""
            SELECT cancel_requested_at, attempt_count, max_attempts, lease_expires_at FROM job_runs
            WHERE tenant_id = %s AND id = %s AND status = 'running'
              AND lease_token = %s AND lease_expires_at > clock_timestamp()
            FOR UPDATE
        """, (lease.tenant, lease.job, lease.token)).fetchone()
        if job is None:
            return False

        report = None
        if job["cancel_requested_at"] is not None:
            status, error, outcome = "cancelled", None, "cancelled"
        elif technical_error is not None:
            status = "dead_letter" if job["attempt_count"] >= job["max_attempts"] else "queued"
            error, outcome = technical_error, "failed"
        else:
            status, error, report = save_validation(conn, lease, output)
            outcome = status

        transition(conn, lease.tenant, lease.job, lease.dataset, status, error, report)
        finish_attempt(conn, lease.tenant, lease.job, lease.token, outcome, error)
        # Fence publication even if writing a large cycle report exhausted the lease.
        still_owned = conn.execute("SELECT %s::timestamptz > clock_timestamp() AS ok",
                                   (job["lease_expires_at"],)).fetchone()["ok"]
        if not still_owned:
            conn.rollback()
            return False
        return True


def run_job(store, lease):
    path = store.archive_path(lease.tenant, lease.file)
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PG")}
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", PYTHONIOENCODING="UTF-8")
    deadline = monotonic() + lease.max_seconds
    result = None
    technical_error = None
    process = None
    try:
        (ROOT / ".cache").mkdir(exist_ok=True)
        with TemporaryFile(dir=ROOT / ".cache") as output:
            process = subprocess.Popen(
                [sys.executable, "-m", "backend.app.parse_job", str(path), lease.archive_format,
                 lease.digest, str(lease.max_archive), str(lease.max_expanded)],
                cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
            )
            try:
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        technical_error = "VALIDATION_TIMEOUT"
                        break
                    try:
                        code = process.wait(timeout=min(remaining, HEARTBEAT_SECONDS))
                    except subprocess.TimeoutExpired:
                        control = heartbeat(store, lease)
                        if control == "lost":
                            return False
                        if control == "cancelled":
                            break
                        continue
                    if code:
                        technical_error = "SOURCE_HASH_MISMATCH" if code == 2 else "VALIDATION_PROCESS_FAILED"
                    else:
                        output.seek(0)
                        result = check_profile(json.load(output), lease.profile)
                    break
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
    except (OSError, ValueError, subprocess.SubprocessError):
        if process is not None and process.poll() is None:
            # Leave recovery to lease expiry if the operating system could not reap the child.
            return False
        technical_error = "VALIDATION_PROCESS_FAILED"
    # Release the parser and its output handle before changing the job state or making it retryable.
    return publish(store, lease, output=result, technical_error=technical_error)


def work(store: Store, *, once: bool = False, ready=None):
    from backend.app import development_worker

    worker_id = f"sentinel-worker-{uuid4()}"
    handlers = deque(((claim, run_job), (development_worker.claim, development_worker.run_job)))
    rotation = deque()
    while True:
        with store.transaction() as conn:
            tenants = [row["tenant"] for row in conn.execute("SELECT sentinel_worker_tenants() AS tenant")]
        if set(rotation) != set(tenants):
            rotation = deque(tenants)
        if ready:
            ready.set()
        for _ in range(len(rotation)):
            tenant = rotation[0]
            rotation.rotate(-1)
            for claim_next, execute in handlers:
                lease = claim_next(store, tenant, worker_id)
                if lease is not None:
                    execute(store, lease)
                    break
            else:
                continue
            handlers.rotate()
            break
        else:
            if once:
                return
            sleep(1)
            continue
        if once:
            return


def main() -> int:
    try:
        if sys.argv[1:] not in ([], ["--once"]):
            print("Usage: python -m backend.app.worker [--once]", file=sys.stderr)
            return 2
        work(development_store(), once=sys.argv[1:] == ["--once"])
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception:
        print("The local worker stopped. Check the migrations, local storage and database connection.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
