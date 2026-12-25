"""Compatibility reports, pinned inference submissions and tenant read models."""

import csv
from dataclasses import asdict
from datetime import timezone
from io import StringIO
from typing import Literal
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from backend.app.archives import ArchiveLimits
from backend.app.compatibility import Channel, Finding, SensorSchema, assess_compatibility
from backend.app.experiment_config import INFERENCE_KIND, Input
from backend.app.experiment_store import dataset_input, enqueue, read_records as experiment_records, receipt, schema_for
from backend.app.features import EXTRACTOR_VERSION, feature_columns
from backend.app.registry_store import model_descriptor, model_input
from backend.app.validation_store import (
    Problem, fetch_one, not_found, record_submission, replay, request_hash,
)

DEFAULT_INTERVAL_MS = 200


class CompatibilityRequest(Input):
    dataset_id: UUID
    model_id: UUID


class InferenceRequest(CompatibilityRequest):
    asset_id: UUID
    mode: Literal["batch", "paced_replay"]
    replay_interval_ms: int | None = Field(default=None, ge=100, le=5000, strict=True)
    acknowledge_external_domain: bool = Field(strict=True)

    @model_validator(mode="after")
    def check_interval(self):
        if "replay_interval_ms" in self.model_fields_set and self.replay_interval_ms is None:
            raise ValueError("Provide an interval in milliseconds or omit the interval.")
        if self.mode == "batch" and self.replay_interval_ms is not None:
            raise ValueError("The interval applies to paced replay.")
        return self


def compatibility(conn, tenant, dataset, model):
    asset = fetch_one(conn, tenant, "assets", dataset["asset_id"])
    profile = fetch_one(conn, tenant, "profiles", model["profile_id"])
    required = SensorSchema(profile["schema_key"], profile["version"], profile["duration_seconds"],
                            tuple(Channel(**channel) for channel in model["required_channels"]))
    findings = []
    try:
        lineage = model["model_card"]["lineage"]
        columns = feature_columns(lineage["feature_profile"], lineage["extractor_version"])
        if (lineage["extractor_version"] != model["extractor_version"] or
                lineage["predictors"] != [column.name for column in columns] or
                {channel.sensor_id for channel in required.channels} != {column.sensor_id for column in columns}):
            raise ValueError("Model predictor contract mismatch.")
    except (KeyError, ValueError):
        findings.append(asdict(Finding("MODEL_FEATURE_MISMATCH", "The frozen predictor contract is unsupported.")))

    synthetic = "synthetic_demo" in (asset["provenance"], dataset["provenance"])
    warning = ("Synthetic equipment or cycles are for simulation only." if synthetic else
               "External domain. Physical operating conditions are outside the model's verified domain.")
    if model["validation_scope"] == "synthetic_only":
        warning += " This model was fitted on synthetic cycles."
    if dataset["status"] == "valid" and dataset["native_schema"] is not None:
        report = assess_compatibility(schema_for({"manifest": dataset["native_schema"]}), required,
                                      extractor_version=EXTRACTOR_VERSION,
                                      required_extractor_version=model["extractor_version"],
                                      provenance=dataset["provenance"])
        findings.extend(asdict(finding) for finding in report.findings)
    else:
        findings.append(asdict(Finding("DATASET_NOT_READY", "Select a successfully validated archive.")))
        findings.extend(finding for finding in (dataset["validation"] or {}).get("findings", [])
                        if finding["severity"] == "error")

    validated = (asset["provenance"] == dataset["provenance"] == "reference_uci447"
                 and model["validation_scope"] == "single_reference_rig")
    return {"schema_compatible": not findings, "validated_domain": validated,
            "required_channels": [asdict(channel) for channel in required.channels],
            "findings": findings, "scope_warning": None if validated else warning}


def preview(conn, tenant, actor, key, data):
    operation = "check_inference_compatibility"
    digest = request_hash(data)
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous
    dataset = fetch_one(conn, tenant, "datasets", UUID(data["dataset_id"]))
    model = model_input(conn, tenant, UUID(data["model_id"]))
    model_descriptor(model)
    report = jsonable_encoder(compatibility(conn, tenant, dataset, model))
    record_submission(conn, tenant, actor, operation, key, digest, 200, report)
    return report


def submit(conn, tenant, actor, key, data):
    operation = "submit_inference"
    digest = request_hash(data)
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous
    asset_id, dataset_id, model_id = (UUID(data[field]) for field in ("asset_id", "dataset_id", "model_id"))
    asset = fetch_one(conn, tenant, "assets", asset_id)
    dataset = fetch_one(conn, tenant, "datasets", dataset_id)
    model = model_input(conn, tenant, model_id)
    model_descriptor(model)
    if dataset["asset_id"] != asset_id or asset["archived_at"] or model["profile_id"] != asset["profile_id"]:
        raise Problem(409, "INFERENCE_ASSET_MISMATCH", "Select an active asset and its own dataset and sensor profile.")
    deployment = conn.execute("""
        SELECT id FROM sentinel_deployments
        WHERE tenant_id = %s AND asset_id = %s AND model_id = %s AND retired_at IS NULL
    """, (tenant, asset_id, model_id)).fetchone()
    if deployment is None:
        raise Problem(409, "INFERENCE_MODEL_NOT_ACTIVE", "Choose the currently deployed model for this asset.")
    report = compatibility(conn, tenant, dataset, model)
    if not report["schema_compatible"]:
        codes = ", ".join(dict.fromkeys(finding["code"] for finding in report["findings"]))
        raise Problem(422, "INFERENCE_INCOMPATIBLE", f"The input cannot be scored. Compatibility findings include {codes}.")
    if not report["validated_domain"] and not data["acknowledge_external_domain"]:
        raise Problem(422, "EXTERNAL_DOMAIN_ACK_REQUIRED", "Acknowledge the physical domain limits before starting.")
    ready = dataset_input(conn, tenant, dataset_id)
    count = conn.execute("""
        SELECT count(*) AS count FROM sentinel_cycles
        WHERE tenant_id = %s AND dataset_id = %s AND validation_status = 'valid'
    """, (tenant, dataset_id)).fetchone()["count"]
    if not count:
        raise Problem(422, "INFERENCE_EMPTY", "This dataset has no validated cycles.")
    paced = data["mode"] == "paced_replay"
    interval = (data["replay_interval_ms"] or DEFAULT_INTERVAL_MS) if paced else None
    if paced and (count - 1) * interval >= ready["max_seconds"] * 1000:
        raise Problem(422, "REPLAY_BUDGET_EXCEEDED", "Choose a shorter interval or a smaller dataset for this job budget.")
    job, batch = uuid4(), uuid4()
    enqueue(conn, tenant, actor, job, INFERENCE_KIND, dataset_id, batch)
    conn.execute("""
        INSERT INTO sentinel_inference_batches (id, tenant_id, asset_id, dataset_id, model_id, job_id,
            mode, simulation, compatibility_report, deployment_id, replay_interval_ms)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (batch, tenant, asset_id, dataset_id, model_id, job, data["mode"],
          paced or "synthetic_demo" in (dataset["provenance"], asset["provenance"]),
          Jsonb(report), deployment["id"], interval))
    return receipt(conn, tenant, actor, operation, key, digest, job, INFERENCE_KIND, batch)


BATCHES = """
    SELECT b.id, b.asset_id, b.dataset_id, b.model_id, b.job_id, b.deployment_id, b.mode, b.simulation,
           b.replay_interval_ms, b.compatibility_report AS compatibility, e.scope AS evaluation_scope, b.created_at,
           (SELECT count(*) FROM sentinel_predictions p WHERE p.tenant_id = b.tenant_id
            AND p.batch_id = b.id) AS prediction_count
    FROM sentinel_inference_batches b
    LEFT JOIN sentinel_deployments d ON (d.tenant_id,d.id) = (b.tenant_id,b.deployment_id)
    LEFT JOIN sentinel_evaluations e ON (e.tenant_id,e.id) = (d.tenant_id,d.evaluation_id)
"""
PREDICTIONS = """
    SELECT p.id, p.batch_id, p.cycle_id, c.source_cycle_key, b.model_id, p.predicted_class, p.probabilities,
           b.mode, b.simulation, e.scope AS evaluation_scope,
           p.scope_warning, p.explanation, p.acknowledged_by, p.acknowledged_at, p.acknowledgement_note,
           p.created_at, p.ordinal,
           (SELECT a.target FROM sentinel_annotations a WHERE a.tenant_id = p.tenant_id
            AND a.cycle_id = p.cycle_id AND a.status = 'accepted') AS accepted_label
    FROM sentinel_predictions p
    JOIN sentinel_inference_batches b ON (b.tenant_id,b.id) = (p.tenant_id,p.batch_id)
    JOIN sentinel_cycles c ON (c.tenant_id,c.dataset_id,c.id) = (p.tenant_id,p.dataset_id,p.cycle_id)
    LEFT JOIN sentinel_deployments d ON (d.tenant_id,d.id) = (b.tenant_id,b.deployment_id)
    LEFT JOIN sentinel_evaluations e ON (e.tenant_id,e.id) = (d.tenant_id,d.evaluation_id)
"""


def read_records(conn, tenant, relation, *, record=None, cursor=None, limit=25,
                 asset=None, simulation=None, batch=None, acknowledged=None, completed=False):
    predictions = relation == "predictions"
    source, alias = (PREDICTIONS, "p") if predictions else (BATCHES, "b")
    where = [f"{alias}.tenant_id = %s"]
    inputs = [tenant]
    if record is not None:
        row = conn.execute(f"{source} WHERE {where[0]} AND {alias}.id = %s", (tenant, record)).fetchone()
        if row is None:
            raise not_found()
        return row
    if asset is not None:
        fetch_one(conn, tenant, "assets", asset)
    if batch is not None:
        read_records(conn, tenant, "batches", record=batch)
    for field, value in (("b.asset_id", asset), ("b.simulation", simulation), ("p.batch_id", batch)):
        if value is not None:
            where.append(f"{field} = %s")
            inputs.append(value)
    if completed:
        where.append("""EXISTS (SELECT FROM job_runs j
                         WHERE (j.tenant_id, j.id) = (b.tenant_id, b.job_id) AND j.status = 'succeeded')""")
    order = f"{alias}.created_at"
    if batch is not None:
        order = "COALESCE(p.ordinal, 0)"
    if cursor is not None:
        # Acknowledgement can move the anchor out of the queue without moving its sort position.
        # Keep the anchor scoped to the tenant and the other filters.
        conditions = " AND ".join(where)
        anchor = conn.execute(f"SELECT * FROM ({source} WHERE {conditions} AND {alias}.id = %s) item",
                              (*inputs, cursor)).fetchone()
        if anchor is None:
            raise not_found()
        where.append(f"({order}, {alias}.id) > (%s, %s)")
        inputs.extend((anchor["created_at"] if batch is None else anchor["ordinal"] or 0, cursor))
    if acknowledged is not None:
        where.append("(p.acknowledged_at IS NOT NULL) = %s")
        inputs.append(acknowledged)
    rows = conn.execute(f"{source} WHERE {' AND '.join(where)} ORDER BY {order}, {alias}.id LIMIT %s",
                        (*inputs, limit + 1)).fetchall()
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def spreadsheet_cell(value):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def prediction_csv(conn, tenant, batch_id):
    batch = read_records(conn, tenant, "batches", record=batch_id)
    dataset = fetch_one(conn, tenant, "datasets", batch["dataset_id"])
    model = experiment_records(conn, tenant, "models", record=batch["model_id"])
    limit = ArchiveLimits().max_cycles
    rows = conn.execute(f"""
        SELECT id, cycle_id, source_cycle_key, predicted_class, probabilities, accepted_label, created_at, scope_warning
        FROM ({PREDICTIONS} WHERE p.tenant_id = %s AND p.batch_id = %s) prediction
        ORDER BY COALESCE(ordinal, 0), id LIMIT %s
    """, (tenant, batch_id, limit + 1)).fetchall()
    if len(rows) > limit:
        raise Problem(409, "EXPORT_LIMIT", "The batch exceeds the supported native cycle count.")

    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("batch_id", "prediction_id", "cycle_id", "source_cycle_key", "dataset_id", "dataset_sha256",
                     "dataset_provenance", "model_id", "model_artifact_sha256", "training_split_sha256",
                     "deployment_id", "mode", "simulation", "evaluation_scope", "scope_warning", "predicted_class",
                     "probability_0", "probability_1", "probability_2", "accepted_label", "published_at_utc"))
    for row in rows:
        writer.writerow((batch_id, row["id"], row["cycle_id"], spreadsheet_cell(row["source_cycle_key"]),
                         dataset["id"], dataset["source_sha256"], dataset["provenance"], model["id"],
                         model["artifact_sha256"], model["training_split_sha256"], batch["deployment_id"],
                         batch["mode"], batch["simulation"], batch["evaluation_scope"],
                         spreadsheet_cell(row["scope_warning"]), row["predicted_class"], *row["probabilities"],
                         row["accepted_label"], row["created_at"].astimezone(timezone.utc).isoformat()))
    return output.getvalue()
