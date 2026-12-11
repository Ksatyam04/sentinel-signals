"""Tenant-scoped submissions, lineage and read models for development experiments."""

from dataclasses import asdict
from tempfile import TemporaryDirectory
from pathlib import Path
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from backend.app.archives import MATRIX_FORMAT, ParsedCycle
from backend.app.compatibility import Channel, SensorSchema, hydraulic_findings
from backend.app.experiment_artifacts import finalize
from backend.app.experiment_config import EXPERIMENT_KIND, FEATURE_KIND
from backend.app.features import FEATURE_PROFILES, FeatureSource, feature_columns
from backend.app.splits import build_split
from backend.app.store import job_event
from backend.app.validation_store import Problem, audit, not_found, record_submission, replay, request_hash


FEATURE = """
    SELECT id, dataset_id, job_id, extractor_version, COALESCE(feature_schema->'columns', '[]'::jsonb) AS columns,
           artifact_file_id
    FROM sentinel_feature_sets
"""
SPLIT = """
    SELECT id, dataset_id, method, assignment_sha256, holdout_state,
           (counts->>'feature_set_id')::uuid AS feature_set_id,
           (counts->>'development_cycles')::integer AS development_cycles,
           (counts->>'holdout_cycles')::integer AS holdout_cycles,
           COALESCE(counts->'limitations', '[]'::jsonb) AS limitations
    FROM sentinel_split_protocols
"""
EXPERIMENT = """
    SELECT id, feature_set_id, split_protocol_id, job_id, candidates, resource_budget,
           COALESCE(development_results->'candidate_model_ids', '[]'::jsonb) AS candidate_model_ids,
           COALESCE(development_results->'development_metrics', '[]'::jsonb) AS development_metrics,
           NULLIF(development_results, '{}'::jsonb) - 'candidate_model_ids' - 'development_metrics'
               AS development_report
    FROM sentinel_experiments
"""
MODEL = """
    SELECT id, name, algorithm, profile_id, artifact_sha256, extractor_version, required_channels,
           validation_scope, NULLIF(development_metrics, '{}'::jsonb) AS development_metrics,
           model_card->'lineage'->>'source_sha256' AS training_source_sha256,
           model_card->'lineage'->>'split_sha256' AS training_split_sha256,
           configuration_sha256, frozen_at, archived_at
    FROM sentinel_models
"""
RELATIONS = {"feature-sets": FEATURE, "split-protocols": SPLIT, "experiments": EXPERIMENT, "models": MODEL}


def read_records(conn, tenant, relation, *, record=None, cursor=None, limit=25, dataset=None):
    source = RELATIONS[relation]
    if record is not None:
        row = conn.execute(f"{source} WHERE tenant_id = %s AND id = %s", (tenant, record)).fetchone()
        if row is None:
            raise not_found()
        return row
    rows = conn.execute(f"""
        {source} WHERE tenant_id = %s AND (%s::uuid IS NULL OR id > %s)
        {"AND dataset_id = %s" if dataset is not None else ""}
        ORDER BY id LIMIT %s
    """, (tenant, cursor, cursor, *((dataset,) if dataset is not None else ()), limit + 1)).fetchall()
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def dataset_input(conn, tenant, dataset):
    row = conn.execute("""
        SELECT d.id, d.asset_id, d.file_id, d.profile_id, d.source_sha256, d.format, d.manifest, d.provenance, d.status,
               f.sha256 AS file_sha256, f.status AS file_status,
               COALESCE(s.max_upload_mb, 100) AS max_archive,
               COALESCE(s.max_expanded_mb, 2048) AS max_expanded,
               COALESCE(s.max_job_seconds, 600) AS max_seconds
        FROM sentinel_datasets d
        JOIN stored_files f ON (f.tenant_id, f.id) = (d.tenant_id, d.file_id)
        LEFT JOIN sentinel_settings s ON s.tenant_id = d.tenant_id
        WHERE d.tenant_id = %s AND d.id = %s
    """, (tenant, dataset)).fetchone()
    if row is None:
        raise not_found()
    if (row["status"], row["file_status"]) != ("valid", "available"):
        raise Problem(409, "DATASET_NOT_READY", "A validated dataset with its original file is required.")
    if row["file_sha256"] != row["source_sha256"]:
        raise Problem(409, "SOURCE_HASH_MISMATCH", "The original archive metadata failed its integrity check.")
    return row


def schema_for(dataset):
    manifest = dataset["manifest"]
    return SensorSchema(manifest["schema_key"], manifest["schema_version"], manifest["duration_seconds"],
                        tuple(Channel(**channel) for channel in manifest["channels"]))


def label_source(conn, tenant, dataset):
    rows = conn.execute("""
        SELECT source_cycle_key, metadata->'source_pump_leakage' AS label
        FROM sentinel_cycles WHERE tenant_id = %s AND dataset_id = %s AND validation_status = 'valid'
        ORDER BY source_cycle_key
    """, (tenant, dataset["id"])).fetchall()
    if dataset["format"] == MATRIX_FORMAT:
        rows.sort(key=lambda row: int(row["source_cycle_key"]))
    return FeatureSource(schema_for(dataset), dataset["provenance"], "",
                         tuple(ParsedCycle(row["source_cycle_key"], row["label"]) for row in rows),
                         dataset["source_sha256"], dataset["format"])


def feature_input(conn, tenant, feature_id):
    feature = conn.execute("""
        SELECT fs.*, f.sha256 AS file_sha256, d.format
        FROM sentinel_feature_sets fs
        JOIN sentinel_datasets d ON (d.tenant_id, d.id) = (fs.tenant_id, fs.dataset_id)
        LEFT JOIN stored_files f ON (f.tenant_id, f.id) = (fs.tenant_id, fs.artifact_file_id)
            AND f.status = 'available'
        WHERE fs.tenant_id = %s AND fs.id = %s
    """, (tenant, feature_id)).fetchone()
    if feature is None:
        raise not_found()
    if feature["file_sha256"] is None:
        raise Problem(409, "FEATURE_SET_NOT_READY", "Wait for successful feature extraction.")
    return feature


def feature_spec(conn, tenant, feature_id, job):
    row = conn.execute("""
        SELECT * FROM sentinel_feature_sets WHERE tenant_id = %s AND id = %s AND job_id = %s
    """, (tenant, feature_id, job)).fetchone()
    if row is None:
        raise not_found()
    return row


def enqueue(conn, tenant, actor, job, kind, dataset, record, *, extra_payload=None):
    conn.execute("""
        INSERT INTO job_runs(id, tenant_id, kind, payload, progress_detail, requested_by)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (job, tenant, kind, Jsonb({"dataset_id": str(dataset), "resource_id": str(record), **(extra_payload or {})}),
          Jsonb({"stage": "Awaiting worker"}), actor))
    job_event(conn, tenant, job, dataset, "queued")


def receipt(conn, tenant, actor, operation, key, digest, job, kind, record):
    body = {"job_id": str(job), "resource_id": str(record), "resource_type": kind, "status": "queued"}
    record_submission(conn, tenant, actor, operation, key, digest, 202, body)
    audit(conn, tenant, actor, operation, kind, record)
    return body


def submit_features(conn, tenant, actor, key, dataset_id, data):
    digest = request_hash({"dataset_id": str(dataset_id), **data})
    previous = replay(conn, tenant, actor, FEATURE_KIND, key, digest)
    if previous is not None:
        return previous
    dataset = dataset_input(conn, tenant, dataset_id)
    profile, version = data["profile"], data["extractor_version"]
    if hydraulic_findings(schema_for(dataset), FEATURE_PROFILES[profile]):
        raise Problem(422, "FEATURE_PROFILE_INCOMPATIBLE", "The dataset lacks the native feature profile channels.")
    job, feature = uuid4(), uuid4()
    columns = feature_columns(profile, version)
    enqueue(conn, tenant, actor, job, FEATURE_KIND, dataset_id, feature)
    conn.execute("""
        INSERT INTO sentinel_feature_sets(id, tenant_id, dataset_id, job_id, extractor_version,
            configuration, feature_schema, source_sha256)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    """, (feature, tenant, dataset_id, job, version, Jsonb({"profile": profile}),
          Jsonb({"columns": [column.name for column in columns], "fields": [asdict(c) for c in columns]}),
          dataset["source_sha256"]))
    return receipt(conn, tenant, actor, FEATURE_KIND, key, digest, job, "feature_set", feature)


def create_split(store, conn, tenant, actor, key, data):
    from backend.app.experiment_inputs import read_features

    operation = "create_split"
    digest = request_hash(data)
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous
    dataset = dataset_input(conn, tenant, UUID(data["dataset_id"]))
    latest = conn.execute("""
        SELECT fs.id FROM sentinel_feature_sets fs
        JOIN job_runs j ON (j.tenant_id, j.id) = (fs.tenant_id, fs.job_id)
        WHERE fs.tenant_id = %s AND fs.dataset_id = %s AND fs.artifact_file_id IS NOT NULL
            AND j.status = 'succeeded' AND j.kind = %s
        ORDER BY j.updated_at DESC, fs.id DESC LIMIT 1
    """, (tenant, dataset["id"], FEATURE_KIND)).fetchone()
    if latest is None:
        raise Problem(409, "FEATURE_SET_NOT_READY", "Extract features successfully before creating a split.")
    feature = feature_input(conn, tenant, latest["id"])
    try:
        batch = read_features(store, tenant, feature)
        manifest = build_split(batch, label_source(conn, tenant, dataset), method=data["method"], seed=data["seed"],
                               holdout_fraction=data["holdout_fraction"], cv_folds=data["cv_folds"])
    except ValueError as error:
        # Use one stable message without local paths, cycle IDs or targets.
        raise Problem(422, "SPLIT_INPUT_INVALID",
                      "Use labeled cycles with sufficient distinct native groups and compatible features.") from error
    with TemporaryDirectory(dir=store.artifacts, prefix="split-") as scratch:
        path = Path(scratch) / "assignments.json"
        path.write_bytes(manifest.to_bytes())
        artifact = finalize(store, tenant, path, "json")
    artifact.insert(conn, tenant, actor)
    protocol = uuid4()
    counts = {"feature_set_id": str(feature["id"]), "development_cycles": sum(manifest.support.development),
              "holdout_cycles": sum(manifest.support.holdout), "limitations": list(manifest.limitations)}
    conn.execute("""
        INSERT INTO sentinel_split_protocols(id, tenant_id, dataset_id, assignments_file_id, assignment_sha256,
            method, seed, counts)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    """, (protocol, tenant, dataset["id"], artifact.id, artifact.digest, manifest.method, manifest.seed, Jsonb(counts)))
    body = {"id": str(protocol), "dataset_id": str(dataset["id"]), "method": manifest.method,
            "assignment_sha256": artifact.digest, "holdout_state": "sealed", **counts}
    record_submission(conn, tenant, actor, operation, key, digest, 201, body)
    audit(conn, tenant, actor, operation, "split_protocol", protocol)
    return body


def check_lineage(feature, split, dataset):
    if (feature["dataset_id"] != split["dataset_id"] or feature["dataset_id"] != dataset["id"]
            or feature["source_sha256"] != dataset["source_sha256"]
            or split["counts"].get("feature_set_id") != str(feature["id"])):
        raise Problem(409, "SPLIT_FEATURE_MISMATCH", "Choose the feature set bound to this split protocol.")
    if split["holdout_state"] != "sealed":
        raise Problem(409, "HOLDOUT_NOT_SEALED", "This development path requires a sealed split.")


def split_input(conn, tenant, split_id):
    row = conn.execute("""
        SELECT s.* FROM sentinel_split_protocols s
        JOIN stored_files f ON (f.tenant_id, f.id) = (s.tenant_id, s.assignments_file_id)
            AND f.sha256 = s.assignment_sha256 AND f.status = 'available'
        WHERE s.tenant_id = %s AND s.id = %s
    """, (tenant, split_id)).fetchone()
    if row is None:
        raise not_found()
    return row


def submit_experiment(conn, tenant, actor, key, data):
    digest = request_hash(data)
    previous = replay(conn, tenant, actor, EXPERIMENT_KIND, key, digest)
    if previous is not None:
        return previous
    feature = feature_input(conn, tenant, UUID(data["feature_set_id"]))
    split = split_input(conn, tenant, UUID(data["split_protocol_id"]))
    dataset = dataset_input(conn, tenant, feature["dataset_id"])
    check_lineage(feature, split, dataset)
    budget = data["resource_budget"]
    if budget["max_seconds"] > dataset["max_seconds"]:
        raise Problem(422, "WORKSPACE_TIME_LIMIT", "The time budget exceeds the workspace job limit.")
    job, experiment = uuid4(), uuid4()
    enqueue(conn, tenant, actor, job, EXPERIMENT_KIND, dataset["id"], experiment)
    conn.execute("""
        INSERT INTO sentinel_experiments(id, tenant_id, feature_set_id, split_protocol_id, job_id,
            candidates, resource_budget)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """, (experiment, tenant, feature["id"], split["id"], job, Jsonb(data["candidates"]), Jsonb(budget)))
    return receipt(conn, tenant, actor, EXPERIMENT_KIND, key, digest, job, "experiment", experiment)
