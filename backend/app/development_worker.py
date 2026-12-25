"""Supervise feature and experiment jobs, with lease-fenced artifact publication."""

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from backend.app.compatibility import CHANNEL_BY_ID
from backend.app.experiment_artifacts import finalize, read_json, write_json
from backend.app.experiment_config import EVALUATION_KIND, EXPERIMENT_KIND, FEATURE_KIND, INFERENCE_KIND, MONITORING_KIND
from backend.app.experiment_store import (
    check_lineage, dataset_input, feature_input, feature_spec, label_source, split_input,
)
from backend.app.features import FEATURE_PROFILES
from backend.app.registry_store import SOURCE_FAMILY, lock_exposure_groups
from backend.app.store import job_event, tenant_lock
from backend.app.supervisor import start_job
from backend.app.validation_store import MIB, Problem
from backend.app.worker import HEARTBEAT_SECONDS, LEASE_SECONDS, finish_attempt, scope
from scripts.runtime import ROOT

KINDS = (FEATURE_KIND, EXPERIMENT_KIND, EVALUATION_KIND, INFERENCE_KIND, MONITORING_KIND)
RUN_STAGES = {FEATURE_KIND: "Extracting native features", EXPERIMENT_KIND: "Fitting development candidates",
              EVALUATION_KIND: "Scoring frozen holdout bundle", INFERENCE_KIND: "Scoring validated cycles",
              MONITORING_KIND: "Comparing batch and reference samples"}


@dataclass(frozen=True)
class DevelopmentLease:
    tenant: UUID
    job: UUID
    token: UUID
    dataset: UUID
    record: UUID
    actor: UUID
    kind: str


class ChildNotReaped(RuntimeError):
    """Leave the lease to expire when the OS cannot stop a child."""


def transition(conn, lease, status, *, completed=0, total=None, error=None, result=None):
    action = {EVALUATION_KIND: "Release evaluation", INFERENCE_KIND: "Inference",
              MONITORING_KIND: "Monitoring report"}.get(lease.kind, "Development work")
    stages = {"succeeded": f"{action} complete", "failed": f"{action} failed",
              "cancelled": f"{action} cancelled", "dead_letter": f"{action} lease expired"}
    detail = {"stage": stages[status], "completed_items": completed, "total_items": total}
    progress = 100 if status == "succeeded" else 0
    if lease.kind == INFERENCE_KIND and total and status != "succeeded":
        progress = min(99, 100 * completed // total)
    conn.execute("""
        UPDATE job_runs SET status = %s, progress = %s, progress_detail = %s, error_code = %s,
            result = %s, lease_token = NULL, lease_expires_at = NULL, updated_at = clock_timestamp()
        WHERE tenant_id = %s AND id = %s
    """, (status, progress, Jsonb(detail), error,
          Jsonb(result) if result is not None else None, lease.tenant, lease.job))
    job_event(conn, lease.tenant, lease.job, lease.dataset, status)


def claim(store, tenant, worker_id):
    with store.transaction() as conn:
        scope(conn, tenant)
        tenant_lock(conn, tenant)
        row = conn.execute("""
            SELECT id, status, kind, payload, requested_by, attempt_count, max_attempts,
                lease_token, cancel_requested_at, progress, progress_detail
            FROM job_runs WHERE tenant_id = %s AND kind = ANY(%s) AND (
                (status = 'queued' AND available_at <= clock_timestamp()) OR
                (status = 'running' AND lease_expires_at <= clock_timestamp()))
            ORDER BY available_at, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
        """, (tenant, list(KINDS))).fetchone()
        if row is None:
            return None
        token = uuid4()
        lease = DevelopmentLease(tenant, row["id"], token, UUID(row["payload"]["dataset_id"]),
                                 UUID(row["payload"]["resource_id"]), row["requested_by"], row["kind"])
        if row["status"] == "running":
            finish_attempt(conn, tenant, row["id"], row["lease_token"], "lease_expired", "LEASE_EXPIRED")
        details = {"stage": "Checking inputs"}
        progress = 0
        if lease.kind == INFERENCE_KIND:
            details = {**row["progress_detail"], **details}
            progress = row["progress"]
        rendered = {"completed": details.get("completed_items", 0), "total": details.get("total_items")}
        if row["cancel_requested_at"] is not None:
            transition(conn, lease, "cancelled", **rendered)
            return None
        if row["attempt_count"] >= row["max_attempts"]:
            transition(conn, lease, "dead_letter", error="LEASE_EXPIRED", **rendered)
            return None
        attempt = conn.execute("""
            UPDATE job_runs SET status = 'running', progress = %s, progress_detail = %s, error_code = NULL,
                attempt_count = attempt_count + 1, lease_token = %s,
                lease_expires_at = clock_timestamp() + make_interval(secs => %s), updated_at = clock_timestamp()
            WHERE tenant_id = %s AND id = %s RETURNING attempt_count
        """, (progress, Jsonb(details), token, LEASE_SECONDS, tenant, row["id"])).fetchone()
        conn.execute("""
            INSERT INTO job_attempts(tenant_id, job_id, attempt_no, lease_token, worker_id)
            VALUES (%s, %s, %s, %s, %s)
        """, (tenant, row["id"], attempt["attempt_count"], token, worker_id))
        job_event(conn, tenant, row["id"], lease.dataset, "running")
        return lease


def lock_job(conn, lease):
    return conn.execute("""
        SELECT cancel_requested_at, lease_expires_at, progress_detail FROM job_runs
        WHERE tenant_id = %s AND id = %s AND status = 'running' AND lease_token = %s
          AND lease_expires_at > clock_timestamp() FOR UPDATE
    """, (lease.tenant, lease.job, lease.token)).fetchone()


def heartbeat(store, lease, completed, total):
    stage = RUN_STAGES[lease.kind]
    detail = {"stage": stage, "completed_items": completed, "total_items": total}
    with store.transaction() as conn:
        scope(conn, lease.tenant)
        tenant_lock(conn, lease.tenant)
        row = lock_job(conn, lease)
        if row is None or row["cancel_requested_at"] is not None:
            return False
        changed = row["progress_detail"] != detail
        conn.execute("""
            UPDATE job_runs SET lease_expires_at = clock_timestamp() + make_interval(secs => %s),
                progress = %s, progress_detail = %s,
                updated_at = CASE WHEN %s THEN clock_timestamp() ELSE updated_at END
            WHERE tenant_id = %s AND id = %s
        """, (LEASE_SECONDS, min(99, int(100 * completed / total)), Jsonb(detail), changed,
              lease.tenant, lease.job))
        if changed:
            job_event(conn, lease.tenant, lease.job, lease.dataset, "running")
        return True


def record_development(store, lease, split_id, groups, provenance):
    with store.transaction() as conn:
        scope(conn, lease.tenant)
        tenant_lock(conn, lease.tenant)
        row = lock_job(conn, lease)
        if row is None or row["cancel_requested_at"] is not None:
            return False
        lock_exposure_groups(conn, lease.tenant, SOURCE_FAMILY, groups)
        split = conn.execute("""
            SELECT holdout_state FROM sentinel_split_protocols WHERE tenant_id = %s AND id = %s FOR UPDATE
        """, (lease.tenant, split_id)).fetchone()
        if split is None or split["holdout_state"] != "sealed":
            raise Problem(409, "HOLDOUT_NOT_SEALED", "This development path requires a sealed split.")
        if conn.execute("""
            SELECT 1 FROM sentinel_evaluation_exposures WHERE tenant_id = %s AND source_family_key = %s
              AND canonical_group_sha256 = ANY(%s) AND exposure_kind = 'final' LIMIT 1
        """, (lease.tenant, SOURCE_FAMILY, sorted(groups))).fetchone():
            raise Problem(409, "FINAL_GROUP_IN_DEVELOPMENT", "One or more development groups have a final reservation.")
        conn.execute("""
            INSERT INTO sentinel_evaluation_exposures (tenant_id, source_family_key, canonical_group_sha256,
                exposure_kind, job_id, recorded_by, provenance)
            SELECT %s, %s, x.group_hash, 'development', %s, %s, %s
            FROM unnest(%s::text[]) AS x(group_hash)
            WHERE NOT EXISTS (
                SELECT 1 FROM sentinel_evaluation_exposures e WHERE e.tenant_id = %s AND e.source_family_key = %s
                  AND e.canonical_group_sha256 = x.group_hash AND e.exposure_kind = 'development' AND e.job_id = %s)
        """, (lease.tenant, SOURCE_FAMILY, lease.job, lease.actor, Jsonb(provenance), sorted(groups),
              lease.tenant, SOURCE_FAMILY, lease.job))
        if not lease_current(conn, row):
            conn.rollback()
            return False
        return True


def prepare(store, lease):
    tenant = lease.tenant
    with store.transaction() as conn:
        scope(conn, tenant)
        dataset = dataset_input(conn, tenant, lease.dataset)
        if lease.kind == FEATURE_KIND:
            feature = feature_spec(conn, tenant, lease.record, lease.job)
            return dataset, feature, None, None, None
        experiment = conn.execute("""
            SELECT * FROM sentinel_experiments WHERE tenant_id = %s AND id = %s AND job_id = %s
        """, (tenant, lease.record, lease.job)).fetchone()
        feature = feature_input(conn, tenant, experiment["feature_set_id"])
        split = split_input(conn, tenant, experiment["split_protocol_id"])
        check_lineage(feature, split, dataset)
        source = label_source(conn, tenant, dataset)
    return dataset, feature, experiment, split, source


def feature_plan(store, lease, dataset, feature):
    return {
        "archive": str(store.archive_path(lease.tenant, dataset["file_id"])),
        "source_sha256": dataset["source_sha256"], "format": dataset["format"],
        "archive_limits": {"max_archive_bytes": dataset["max_archive"] * MIB,
                           "max_expanded_bytes": dataset["max_expanded"] * MIB},
        "extractor_version": feature["extractor_version"], "profile": feature["configuration"]["profile"],
    }


def fit_plan(store, lease, dataset, feature, experiment, split, source):
    from backend.app.experiment_inputs import project_development, read_features

    batch = read_features(store, lease.tenant, feature)
    manifest, rows = project_development(store, lease.tenant, split, source, batch)
    if any(total <= validation for fold in manifest.support.validation_folds
           for total, validation in zip(manifest.support.development, fold, strict=True)):
        raise Problem(422, "INSUFFICIENT_DEVELOPMENT_SUPPORT", "Each training fold needs all three target classes.")
    groups = {item.canonical_group_sha256 for item in manifest.assignments if item.validation_fold is not None}
    budget = experiment["resource_budget"]
    plan = {
        "rows": rows, "cv_folds": manifest.cv_folds, "seed": manifest.seed % (2**32),
        "budget": {**budget, "effective_max_seconds": min(dataset["max_seconds"], budget["max_seconds"])},
        "candidates": experiment["candidates"],
        "lineage": {"target": "pump_leakage_0_1_2", "source_sha256": dataset["source_sha256"],
                    "feature_sha256": feature["file_sha256"], "split_sha256": manifest.assignment_sha256,
                    "split_method": manifest.method, "split_seed": manifest.seed,
                    "estimator_seed": manifest.seed % (2**32),
                    "extractor_version": feature["extractor_version"], "feature_profile": batch.profile,
                    "predictors": list(manifest.predictor_columns),
                    "development_cycles": len(rows), "development_groups": len(groups),
                    "holdout_state_at_training": "sealed", "split_limitations": list(manifest.limitations)},
    }
    return plan, groups


def supervise(store, lease, workspace, deadline, total, threads, *, completed=0):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    env.update(OPENBLAS_NUM_THREADS=str(threads), OMP_NUM_THREADS=str(threads),
               MKL_NUM_THREADS=str(threads), BLIS_NUM_THREADS=str(threads))
    prefix = {EVALUATION_KIND: "EVALUATION", INFERENCE_KIND: "INFERENCE",
              MONITORING_KIND: "MONITORING"}.get(lease.kind, "DEVELOPMENT")
    timeout = f"{prefix}_TIMEOUT"
    if monotonic() >= deadline:
        return timeout
    if not heartbeat(store, lease, completed, total):
        return "LEASE_INTERRUPTED"
    process = None
    try:
        command = [sys.executable, "-m", "backend.app.development_job", lease.kind, str(workspace)]
        with start_job(command, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return timeout
                try:
                    code = process.wait(timeout=min(remaining, HEARTBEAT_SECONDS))
                except subprocess.TimeoutExpired:
                    if monotonic() >= deadline:
                        return timeout
                    if lease.kind != INFERENCE_KIND:
                        completed = min(total, sum(1 for _ in workspace.glob("step-*")))
                    if not heartbeat(store, lease, completed, total):
                        return "LEASE_INTERRUPTED"
                else:
                    if monotonic() > deadline:
                        return timeout
                    return {0: None, 2: "SOURCE_HASH_MISMATCH", 3: f"{prefix}_INPUT_INVALID"}.get(
                        code, f"{prefix}_PROCESS_FAILED")
    except (OSError, subprocess.SubprocessError) as error:
        if process is not None and process.poll() is None:
            raise ChildNotReaped from error
        raise


def lease_current(conn, row):
    return conn.execute("SELECT %s::timestamptz > clock_timestamp() AS ok",
                        (row["lease_expires_at"],)).fetchone()["ok"]


def publish(store, lease, *, error=None, save=None, total=None):
    with store.transaction() as conn:
        scope(conn, lease.tenant)
        tenant_lock(conn, lease.tenant)
        row = lock_job(conn, lease)
        if row is None:
            return False
        result = None
        if row["cancel_requested_at"] is not None:
            status, error = "cancelled", None
        elif error is not None:
            status = "failed"
        else:
            result = save(conn)
            status = "succeeded"
        progress = row["progress_detail"]
        transition(conn, lease, status, error=error, result=result,
                   completed=total if status == "succeeded" else progress.get("completed_items", 0),
                   total=total if status == "succeeded" else progress.get("total_items"))
        finish_attempt(conn, lease.tenant, lease.job, lease.token, status, error)
        if not lease_current(conn, row):
            conn.rollback()
            return False
        return True


def save_features(conn, lease, artifact):
    dataset_input(conn, lease.tenant, lease.dataset)
    artifact.insert(conn, lease.tenant, lease.actor)
    conn.execute("""
        UPDATE sentinel_feature_sets SET artifact_file_id = %s WHERE tenant_id = %s AND id = %s AND job_id = %s
    """, (artifact.id, lease.tenant, lease.record, lease.job))
    return {"feature_set_id": str(lease.record)}


def save_experiment(conn, lease, dataset, split, report, artifacts):
    current = dataset_input(conn, lease.tenant, lease.dataset)
    if current["provenance"] != dataset["provenance"]:
        raise Problem(409, "DATASET_CHANGED", "Source provenance changed while the experiment ran.")
    protocol = conn.execute("""
        SELECT holdout_state FROM sentinel_split_protocols WHERE tenant_id = %s AND id = %s FOR UPDATE
    """, (lease.tenant, split["id"])).fetchone()
    if protocol is None or protocol["holdout_state"] != "sealed":
        raise Problem(409, "HOLDOUT_NOT_SEALED", "This development path requires a sealed split.")
    validation_scope = {
        "reference_uci447": "single_reference_rig", "synthetic_demo": "synthetic_only",
        "user_declared": "user_declared_unvalidated",
    }[current["provenance"]]
    lineage = report["lineage"]
    required = [asdict(CHANNEL_BY_ID[sensor]) for sensor in FEATURE_PROFILES[lineage["feature_profile"]]]
    model_ids, metrics = [], []
    for artifact, candidate in zip(artifacts, report["candidates"], strict=True):
        artifact.insert(conn, lease.tenant, lease.actor)
        model_id = uuid4()
        algorithm = candidate["configuration"]["algorithm"]
        card = {"lineage": lineage, "configuration": candidate["configuration"], "budget": report["budget"],
                "runtime": report["runtime"], "artifact_format": "sentinel-model-state-v1",
                "evaluation": "development_only", "provenance": current["provenance"],
                "validation_scope": validation_scope}
        conn.execute("""
            INSERT INTO sentinel_models(id, tenant_id, experiment_id, profile_id, artifact_file_id, name, algorithm,
                artifact_sha256, extractor_version, required_channels, validation_scope, model_card, development_metrics)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (model_id, lease.tenant, lease.record, current["profile_id"], artifact.id, algorithm.replace("_", " "),
              algorithm, artifact.digest, lineage["extractor_version"], Jsonb(required), validation_scope,
              Jsonb(card), Jsonb(candidate["metrics"])))
        model_ids.append(str(model_id))
        metrics.append(candidate["metrics"])
    conn.execute("""
        UPDATE sentinel_experiments SET development_results = %s WHERE tenant_id = %s AND id = %s AND job_id = %s
    """, (Jsonb({**report, "candidate_model_ids": model_ids, "development_metrics": metrics}),
          lease.tenant, lease.record, lease.job))
    return {"experiment_id": str(lease.record), "candidate_model_ids": model_ids}


def run_job(store, lease):
    if lease.kind == MONITORING_KIND:
        from backend.app.monitoring_worker import run_monitoring
        return run_monitoring(store, lease)
    if lease.kind == INFERENCE_KIND:
        from backend.app.inference_worker import run_inference
        return run_inference(store, lease)
    if lease.kind == EVALUATION_KIND:
        from backend.app.registry_worker import run_evaluation
        return run_evaluation(store, lease)
    started = monotonic()
    try:
        dataset, feature, experiment, split, source = prepare(store, lease)
        with TemporaryDirectory(prefix="job-", dir=store.artifacts) as scratch:
            workspace = Path(scratch)
            if lease.kind == FEATURE_KIND:
                plan = feature_plan(store, lease, dataset, feature)
                deadline, total, threads = started + dataset["max_seconds"], 1, 1
            else:
                plan, groups = fit_plan(store, lease, dataset, feature, experiment, split, source)
                deadline = started + plan["budget"]["effective_max_seconds"]
                total = (plan["cv_folds"] + 1) * len(plan["candidates"])
                threads = plan["budget"]["cpu_threads"]
                if monotonic() >= deadline:
                    return publish(store, lease, error="DEVELOPMENT_TIMEOUT")
                recorded = record_development(store, lease, split["id"], groups, {
                    "source": dataset["provenance"], "split_sha256": plan["lineage"]["split_sha256"],
                })
                if not recorded:
                    return publish(store, lease, error="LEASE_INTERRUPTED")
            write_json(workspace / "input.json", plan)
            error = supervise(store, lease, workspace, deadline, total, threads)
            if error is not None:
                return publish(store, lease, error=error)
            # A short child can exit between heartbeats after a cancellation request.
            # Check ownership and cancellation before moving any files out of scratch.
            if not heartbeat(store, lease, total, total):
                return publish(store, lease, error="LEASE_INTERRUPTED")
            if lease.kind == FEATURE_KIND:
                artifact = finalize(store, lease.tenant, workspace / "features.parquet", "parquet")
                return publish(store, lease, total=total, save=lambda conn: save_features(conn, lease, artifact))
            report = read_json(workspace / "result.json")
            report["usage"]["supervised_wall_seconds"] = monotonic() - started
            artifacts = [finalize(store, lease.tenant, workspace / f"candidate-{i}.json", "json")
                         for i in range(len(plan["candidates"]))]
            return publish(store, lease, total=total,
                           save=lambda conn: save_experiment(conn, lease, dataset, split, report, artifacts))
    except ChildNotReaped:
        return False
    except Problem as error:
        return publish(store, lease, error=error.code)
    except (ValueError, OSError, subprocess.SubprocessError):
        return publish(store, lease, error="DEVELOPMENT_INPUT_OR_STORAGE_FAILED")
