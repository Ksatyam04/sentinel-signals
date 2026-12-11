"""Publish batch or paced predictions under a renewable, fenced job lease."""

from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from psycopg.types.json import Jsonb

from backend.app.development_worker import (
    ChildNotReaped, feature_plan, lease_current, lock_job, publish, supervise, transition,
)
from backend.app.experiment_artifacts import read_json, write_json
from backend.app.experiment_store import dataset_input
from backend.app.inference_store import compatibility
from backend.app.registry_store import fitted_state, model_descriptor, model_input
from backend.app.store import job_event, tenant_lock
from backend.app.validation_store import Problem, fetch_one
from backend.app.worker import LEASE_SECONDS, finish_attempt, scope


def prepare(store, lease):
    tenant = lease.tenant
    with store.transaction() as conn:
        scope(conn, tenant)
        batch = conn.execute("""
            SELECT * FROM sentinel_inference_batches
            WHERE tenant_id = %s AND id = %s AND dataset_id = %s AND job_id = %s AND deployment_id IS NOT NULL
        """, (tenant, lease.record, lease.dataset, lease.job)).fetchone()
        if batch is None:
            raise ValueError("The job needs a pinned deployment.")
        dataset = dataset_input(conn, tenant, lease.dataset)
        model = model_input(conn, tenant, batch["model_id"])
        descriptor = model_descriptor(model)
        report = compatibility(conn, tenant, fetch_one(conn, tenant, "datasets", lease.dataset), model)
        if not report["schema_compatible"] or report != batch["compatibility_report"]:
            raise Problem(409, "INFERENCE_COMPATIBILITY_CHANGED", "Compatibility changed before scoring.")
        cycles = {row["source_cycle_key"]: row["id"] for row in conn.execute("""
            SELECT source_cycle_key, id FROM sentinel_cycles
            WHERE tenant_id = %s AND dataset_id = %s AND validation_status = 'valid'
        """, (tenant, lease.dataset)).fetchall()}
        committed = conn.execute("""
            SELECT ordinal, cycle_id FROM sentinel_predictions
            WHERE tenant_id = %s AND batch_id = %s ORDER BY ordinal
        """, (tenant, lease.record)).fetchall()
    ordered_ids = [cycles[key] for key in sorted(cycles)]
    if not cycles or len(committed) > len(cycles) or any(
        row["ordinal"] != index or row["cycle_id"] != cycle
        for index, (row, cycle) in enumerate(zip(committed, ordered_ids), 1)
    ):
        raise ValueError("Published predictions are not a prefix of these validated cycles.")
    lineage = model["model_card"]["lineage"]
    plan = feature_plan(store, lease, dataset, {"extractor_version": model["extractor_version"],
                                               "configuration": {"profile": lineage["feature_profile"]}})
    return batch, cycles, len(committed), dataset["max_seconds"], {
        **plan, "model": fitted_state(store, tenant, model), "model_id": descriptor["id"],
    }


def publish_predictions(store, lease, batch, rows, cycles, completed):
    """Return seconds until the next replay slot, zero on publication, None on lost ownership."""
    tenant = lease.tenant
    interval = batch["replay_interval_ms"]
    with store.transaction() as conn:
        scope(conn, tenant)
        tenant_lock(conn, tenant)
        job = lock_job(conn, lease)
        if job is None or job["cancel_requested_at"] is not None:
            return None
        if interval and completed:
            previous = conn.execute("""
                SELECT EXTRACT(EPOCH FROM created_at + make_interval(secs => %s) - clock_timestamp()) AS wait
                FROM sentinel_predictions WHERE tenant_id = %s AND batch_id = %s AND ordinal = %s
            """, (interval / 1000, tenant, lease.record, completed)).fetchone()
            if previous["wait"] > 0:
                return float(previous["wait"])
        end = completed + 1 if interval else len(rows)
        with conn.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO sentinel_predictions (tenant_id, batch_id, dataset_id, cycle_id, model_id, ordinal,
                    predicted_class, probabilities, scope_warning, explanation, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())
            """, [(tenant, lease.record, lease.dataset, cycles[row["cycle_key"]], batch["model_id"], index,
                   row["predicted_class"], Jsonb(row["probabilities"]), batch["compatibility_report"]["scope_warning"],
                   Jsonb(row["explanation"])) for index, row in enumerate(rows[completed:end], completed + 1)])
        if end == len(rows):
            transition(conn, lease, "succeeded", completed=end, total=end, result={"batch_id": str(lease.record)})
            finish_attempt(conn, tenant, lease.job, lease.token, "succeeded", None)
        else:
            detail = {"stage": "Publishing local replay", "completed_items": end, "total_items": len(rows)}
            conn.execute("""
                UPDATE job_runs SET progress = %s, progress_detail = %s, updated_at = clock_timestamp(),
                    lease_expires_at = clock_timestamp() + make_interval(secs => %s)
                WHERE tenant_id = %s AND id = %s
            """, (min(99, 100 * end // len(rows)), Jsonb(detail), LEASE_SECONDS, tenant, lease.job))
            job_event(conn, tenant, lease.job, lease.dataset, "running")
        if not lease_current(conn, job):
            conn.rollback()
            return None
    return 0


def run_inference(store, lease):
    started = monotonic()
    try:
        batch, cycles, completed, seconds, plan = prepare(store, lease)
        deadline = started + seconds
        total = len(cycles)
        if completed == total:
            # Recover attempts from before final publication and completion shared a transaction.
            return publish(store, lease, total=total, save=lambda _conn: {"batch_id": str(lease.record)})
        with TemporaryDirectory(prefix="inference-", dir=store.artifacts) as scratch:
            workspace = Path(scratch)
            write_json(workspace / "input.json", plan)
            error = supervise(store, lease, workspace, deadline, total, 1, completed=completed)
            if error is not None:
                return publish(store, lease, error=error)
            rows = read_json(workspace / "result.json")
        if [row["cycle_key"] for row in rows] != sorted(cycles):
            raise ValueError("Scored cycles do not match validated cycle identities.")
        while completed < total:
            if monotonic() >= deadline:
                return publish(store, lease, error="INFERENCE_TIMEOUT")
            delay = publish_predictions(store, lease, batch, rows, cycles, completed)
            if delay is None:
                return publish(store, lease, error="LEASE_INTERRUPTED")
            if delay:
                sleep(min(delay, 0.5, max(0, deadline - monotonic())))
                continue
            completed = completed + 1 if batch["replay_interval_ms"] else total
        return True
    except ChildNotReaped:
        return False
    except Problem as error:
        return publish(store, lease, error=error.code)
    except (KeyError, ValueError, OSError, SubprocessError):
        return publish(store, lease, error="INFERENCE_INPUT_OR_STORAGE_FAILED")
