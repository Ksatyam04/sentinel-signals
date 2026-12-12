"""Tenant-scoped monitoring jobs and their persisted report snapshots."""

from typing import Literal
from uuid import UUID, uuid4

from backend.app.experiment_config import MONITORING_KIND, Input
from backend.app.experiment_store import dataset_input, enqueue, receipt, split_input, feature_input
from backend.app.registry_store import model_descriptor, model_input
from backend.app.validation_store import Problem, not_found, replay, request_hash

PRESSURE_OFFSET = "ps1_mean_offset_1_bar"
MIN_DISTRIBUTION_CYCLES = 50


class MonitoringRequest(Input):
    batch_id: UUID
    reference_model_id: UUID
    perturbation: Literal["ps1_mean_offset_1_bar"] | None = None


def completed_batch(conn, tenant, batch_id):
    batch = conn.execute("""
        SELECT b.id, b.asset_id, b.dataset_id, b.model_id, b.job_id, b.mode, b.simulation,
               b.compatibility_report->>'scope_warning' AS scope_warning,
               j.status, j.created_at AS submitted_at, j.updated_at AS finished_at,
               (SELECT EXTRACT(EPOCH FROM (a.finished_at - a.started_at))
                FROM job_attempts a WHERE (a.tenant_id, a.job_id, a.attempt_no)
                  = (j.tenant_id, j.id, j.attempt_count) AND a.outcome = 'succeeded') AS runtime_seconds,
               (SELECT count(*) FROM job_attempts a WHERE (a.tenant_id, a.job_id) = (j.tenant_id, j.id)
                    AND a.error_code IS NOT NULL) AS error_attempt_count
        FROM sentinel_inference_batches b
        JOIN job_runs j ON (j.tenant_id, j.id) = (b.tenant_id, b.job_id)
        WHERE b.tenant_id = %s AND b.id = %s
    """, (tenant, batch_id)).fetchone()
    if batch is None:
        raise not_found()
    if batch["status"] != "succeeded":
        raise Problem(409, "MONITORING_BATCH_NOT_COMPLETE", "Choose an inference batch that finished successfully.")
    return batch


def reference_inputs(conn, tenant, model_id):
    model = model_input(conn, tenant, model_id)
    model_descriptor(model)
    feature = feature_input(conn, tenant, model["feature_set_id"])
    split = split_input(conn, tenant, model["split_protocol_id"])
    lineage = model["model_card"].get("lineage", {})
    if (split["dataset_id"] != feature["dataset_id"]
            or split["counts"].get("feature_set_id") != str(feature["id"])
            or feature["configuration"].get("profile") != lineage.get("feature_profile")
            or feature["extractor_version"] != lineage.get("extractor_version")
            or feature["source_sha256"] != lineage.get("source_sha256")
            or feature["file_sha256"] != lineage.get("feature_sha256")
            or split["assignment_sha256"] != lineage.get("split_sha256")):
        raise Problem(409, "MONITORING_REFERENCE_MISMATCH", "The feature set and split must match the frozen model lineage.")
    return model, feature, split


def submit(conn, tenant, actor, key, data):
    digest = request_hash(data)
    previous = replay(conn, tenant, actor, MONITORING_KIND, key, digest)
    if previous is not None:
        return previous
    batch = completed_batch(conn, tenant, UUID(data["batch_id"]))
    dataset_input(conn, tenant, batch["dataset_id"])
    model, _, _ = reference_inputs(conn, tenant, UUID(data["reference_model_id"]))
    if data["perturbation"] and not batch["simulation"]:
        raise Problem(422, "MONITORING_PERTURBATION_REQUIRES_SIMULATION",
                      "Choose a synthetic batch or paced replay for the pressure feature offset.")
    job, record = uuid4(), uuid4()
    enqueue(conn, tenant, actor, job, MONITORING_KIND, batch["dataset_id"], record,
            extra_payload={"perturbation": data["perturbation"]})
    conn.execute("""
        INSERT INTO sentinel_monitoring_runs (tenant_id, id, batch_id, reference_model_id, job_id, simulation)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (tenant, record, batch["id"], model["id"], job, batch["simulation"]))
    return receipt(conn, tenant, actor, MONITORING_KIND, key, digest, job, MONITORING_KIND, record)


RUNS = """
    SELECT r.id, r.batch_id, r.reference_model_id, r.job_id, r.simulation, r.created_at, r.report,
           b.asset_id, b.dataset_id, b.model_id AS served_model_id, j.status AS job_status,
           j.error_code, j.payload->>'perturbation' AS perturbation
    FROM sentinel_monitoring_runs r
    JOIN sentinel_inference_batches b ON (b.tenant_id, b.id) = (r.tenant_id, r.batch_id)
    JOIN job_runs j ON (j.tenant_id, j.id) = (r.tenant_id, r.job_id)
    WHERE r.tenant_id = %s AND j.kind = 'monitoring_run'
"""


def output(row):
    report = row.pop("report")
    return {
        **row,
        "distribution_metrics": report.get("distribution_metrics", []),
        "limitations": report.get("limitations", []),
        "quality": report.get("quality"),
        "reference": report.get("reference"),
        "accepted_label_count": None if row["simulation"] else report.get("accepted_label_count"),
        "label_backed_metrics": None if row["simulation"] else report.get("label_backed_metrics"),
        "label_coverage": None if row["simulation"] else report.get("label_coverage"),
    }


def read(conn, tenant, *, record=None, simulation=False, cursor=None, limit=25):
    if record is not None:
        row = conn.execute(f"{RUNS} AND r.id = %s", (tenant, record)).fetchone()
        if row is None:
            raise not_found()
        return output(row)
    scoped = f"{RUNS} AND r.simulation = %s"
    params = [tenant, simulation]
    if cursor is not None:
        anchor = conn.execute(f"{scoped} AND r.id = %s", (*params, cursor)).fetchone()
        if anchor is None:
            raise not_found()
        scoped += " AND (r.created_at, r.id) < (%s, %s)"
        params.extend((anchor["created_at"], cursor))
    rows = conn.execute(f"{scoped} ORDER BY r.created_at DESC, r.id DESC LIMIT %s", (*params, limit + 1)).fetchall()
    return {"items": [output(row) for row in rows[:limit]],
            "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}
