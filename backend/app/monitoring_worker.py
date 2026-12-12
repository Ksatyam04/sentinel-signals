"""Snapshot completed inference records and publish reports under the current lease."""

from collections import Counter
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from time import monotonic

from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from backend.app.development_worker import ChildNotReaped, feature_plan, publish, supervise
from backend.app.experiment_artifacts import artifact_path, read_json, write_json
from backend.app.experiment_store import dataset_input
from backend.app.inference_store import compatibility
from backend.app.monitoring_store import MIN_DISTRIBUTION_CYCLES, completed_batch, reference_inputs
from backend.app.validation_store import Problem, fetch_one
from backend.app.worker import scope


def snapshot_predictions(conn, tenant, batch):
    # A replay correction can supersede a shared cycle label in Review. The measured
    # cohort follows the latest explicitly accepted annotation from measured inference.
    return conn.execute("""
        SELECT p.predicted_class, c.source_cycle_key, a.target, a.source, statement_timestamp() AS snapshot_at,
               EXTRACT(EPOCH FROM (a.reviewed_at - a.created_at)) AS review_seconds
        FROM sentinel_predictions p
        JOIN sentinel_cycles c ON (c.tenant_id, c.dataset_id, c.id) = (p.tenant_id, p.dataset_id, p.cycle_id)
        LEFT JOIN LATERAL (
            SELECT a.target, a.source, a.created_at, a.reviewed_at
            FROM sentinel_annotations a
            JOIN sentinel_label_requests r ON (r.tenant_id, r.id) = (a.tenant_id, a.label_request_id)
            JOIN sentinel_predictions origin ON (origin.tenant_id, origin.id) = (r.tenant_id, r.prediction_id)
            JOIN sentinel_inference_batches b ON (b.tenant_id, b.id) = (origin.tenant_id, origin.batch_id)
            WHERE (a.tenant_id, a.cycle_id) = (p.tenant_id, p.cycle_id)
              AND (a.status = 'accepted' OR (a.status = 'superseded' AND a.superseded_by_annotation_id IS NOT NULL))
              AND a.reviewed_at IS NOT NULL AND a.reviewed_by IS NOT NULL AND NOT b.simulation
            ORDER BY a.reviewed_at DESC, a.id DESC LIMIT 1
        ) a ON NOT %s
        WHERE p.tenant_id = %s AND p.batch_id = %s AND p.model_id = %s AND p.dataset_id = %s
        ORDER BY p.ordinal
    """, (batch["simulation"], tenant, batch["id"], batch["model_id"], batch["dataset_id"])).fetchall()


def prepare(store, lease):
    tenant = lease.tenant
    with store.transaction() as conn:
        scope(conn, tenant)
        run = conn.execute("""
            SELECT r.batch_id, r.reference_model_id, r.simulation, j.payload->>'perturbation' AS perturbation
            FROM sentinel_monitoring_runs r
            JOIN job_runs j ON (j.tenant_id, j.id) = (r.tenant_id, r.job_id)
            WHERE r.tenant_id = %s AND r.id = %s AND r.job_id = %s AND r.report = '{}'::jsonb
        """, (tenant, lease.record, lease.job)).fetchone()
        if run is None or (run["perturbation"] and not run["simulation"]):
            raise ValueError("Monitoring needs a pending report with valid simulation scope.")
        batch = completed_batch(conn, tenant, run["batch_id"])
        if batch["dataset_id"] != lease.dataset or batch["simulation"] != run["simulation"]:
            raise ValueError("Monitoring inputs do not match the completed batch.")
        dataset = dataset_input(conn, tenant, lease.dataset)
        record = fetch_one(conn, tenant, "datasets", lease.dataset)
        model, feature, split = reference_inputs(conn, tenant, run["reference_model_id"])
        report = compatibility(conn, tenant, record, model)
        predictions = snapshot_predictions(conn, tenant, batch)
    validation = record["validation"]
    accepted, rejected = validation["accepted_cycles"], validation["quarantined_cycles"]
    if not predictions or len(predictions) != accepted:
        raise ValueError("The successful inference batch lacks its validated prediction set.")
    class_counts = Counter(row["predicted_class"] for row in predictions)
    lineage = model["model_card"]["lineage"]
    return dataset["max_seconds"], jsonable_encoder({
        **feature_plan(store, lease, dataset, feature),
        "feature": {key: feature[key] for key in ("extractor_version", "configuration", "source_sha256",
                                                  "format", "file_sha256")},
        "feature_path": str(artifact_path(store, tenant, feature["artifact_file_id"], "parquet")),
        "split_path": str(artifact_path(store, tenant, split["assignments_file_id"], "json")),
        "simulation": run["simulation"], "perturbation": run["perturbation"], "predictions": predictions,
        "compatibility_codes": [finding["code"] for finding in report["findings"]],
        "quality": {
            "accepted_cycles": accepted, "quarantined_cycles": rejected, "prediction_count": len(predictions),
            "quarantined_fraction": rejected / (accepted + rejected),
            "predicted_class_counts": [class_counts[label] for label in (0, 1, 2)],
            **{key: batch[key] for key in ("submitted_at", "finished_at", "runtime_seconds", "error_attempt_count", "mode")},
        },
        "reference": {
            "feature_profile": lineage["feature_profile"], "extractor_version": model["extractor_version"],
            "validation_scope": model["validation_scope"], "cycle_count": lineage["development_cycles"],
            "split_sha256": split["assignment_sha256"], "feature_sha256": feature["file_sha256"],
            "source_sha256": feature["source_sha256"], "model_sha256": model["configuration_sha256"],
            "minimum_comparison_cycles": MIN_DISTRIBUTION_CYCLES,
            "compatibility_codes": [finding["code"] for finding in report["findings"]],
        },
        "limitations": list(dict.fromkeys(filter(None, [
            "Distribution differences describe samples and do not establish degradation or cause.",
            "The reference is the selected model's development partition. Batch results are observational.",
            "App times describe processing and review. Source cycles provide no verified operating chronology.",
            ("Simulation records are excluded from measured monitoring. The optional PS1 mean offset affects "
             "only the feature comparison and does not rescore predictions." if run["simulation"] else
            "Accuracy describes the reviewed subset. Labels come from measured inference. "
            "Label coverage and selection can bias the result."),
            batch["scope_warning"], report["scope_warning"],
        ]))),
    })


def save_report(conn, lease, report):
    row = conn.execute("""
        UPDATE sentinel_monitoring_runs SET report = %s
        WHERE tenant_id = %s AND id = %s AND job_id = %s AND report = '{}'::jsonb RETURNING id
    """, (Jsonb(report), lease.tenant, lease.record, lease.job)).fetchone()
    if row is None:
        raise ValueError("Report publication requires the original pending run.")
    return {"monitoring_id": str(lease.record)}


def run_monitoring(store, lease):
    started = monotonic()
    try:
        seconds, plan = prepare(store, lease)
        with TemporaryDirectory(prefix="monitoring-", dir=store.artifacts) as scratch:
            workspace = Path(scratch)
            write_json(workspace / "input.json", plan)
            error = supervise(store, lease, workspace, started + seconds, 1, 1)
            if error is not None:
                return publish(store, lease, error=error)
            report = read_json(workspace / "result.json")
            return publish(store, lease, total=1, save=lambda conn: save_report(conn, lease, report))
    except ChildNotReaped:
        return False
    except Problem as error:
        return publish(store, lease, error=error.code)
    except (KeyError, ValueError, TypeError, OSError, SubprocessError):
        return publish(store, lease, error="MONITORING_INPUT_OR_STORAGE_FAILED")
