"""Frozen model records, one-time holdout reservations and asset deployment history."""

from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from backend.app.experiment_artifacts import read_artifact, read_json
from backend.app.experiment_config import EVALUATION_KIND
from backend.app.experiment_store import (
    dataset_input, enqueue, feature_input, label_source, read_records, receipt, split_input,
)
from backend.app.store import emit, job_event
from backend.app.validation_store import Problem, audit, not_found, record_submission, replay, request_hash

SOURCE_FAMILY = "hydraulic-cycle-v1/anchors-v1"
SCORING_PROTOCOL = "hydraulic-release-evaluation-v1"
EXPLORATORY_WARNING = "Exploratory evaluation. This release supplies no fresh confirmatory evidence."
MEASURES = {
    "labels": [0, 1, 2],
    "scores": ["macro_f1", "balanced_accuracy", "per_class_precision_recall_f1_and_support", "confusion_matrix"],
    "averaging": "Classes with measured support",
    "latency": "p95 single-cycle scoring, first 20 cycles at most",
    "memory": "Peak working set of the scoring process",
    "reporting": "Selected and predeclared baselines on identical held-out cycles, with no winner reselection",
}


def lock_exposure_groups(conn, tenant, family, groups):
    # All writers share this namespace and acquire group locks in sorted order.
    conn.execute("""
        SELECT pg_advisory_xact_lock(hashtextextended(%s || group_hash, 0))
        FROM (SELECT unnest(%s::text[]) AS group_hash ORDER BY group_hash) AS groups
    """, (f"sentinel-exposure:{tenant}:{family}:", sorted(groups))).fetchall()


def model_input(conn, tenant, model_id):
    row = conn.execute("""
        SELECT m.*, f.sha256 AS file_hash, f.status AS file_status,
               e.feature_set_id, e.split_protocol_id, j.status AS job_status
        FROM sentinel_models m
        JOIN stored_files f ON (f.tenant_id, f.id) = (m.tenant_id, m.artifact_file_id)
        JOIN sentinel_experiments e ON (e.tenant_id, e.id) = (m.tenant_id, m.experiment_id)
        JOIN job_runs j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
        WHERE m.tenant_id = %s AND m.id = %s
    """, (tenant, model_id)).fetchone()
    if row is None:
        raise not_found()
    if (row["archived_at"] or row["job_status"] != "succeeded" or row["file_status"] != "available"
            or row["file_hash"] != row["artifact_sha256"]):
        raise Problem(409, "MODEL_UNAVAILABLE", "An available model from a completed development run is required.")
    return row


def configuration(model):
    card = model["model_card"]
    return {**{key: card[key] for key in ("artifact_format", "configuration", "lineage") if key in card},
            "algorithm": model["algorithm"], "extractor_version": model["extractor_version"],
            "required_channels": model["required_channels"], "profile_id": str(model["profile_id"]),
            "validation_scope": model["validation_scope"]}


def fitted_state(store, tenant, model):
    try:
        document = read_json(read_artifact(store, tenant, model["artifact_file_id"], model["artifact_sha256"], "json"))
    except FileNotFoundError:
        raise Problem(409, "MODEL_UNAVAILABLE", "The model artifact is unavailable.") from None
    except ValueError:
        raise Problem(409, "MODEL_FORMAT_INVALID", "The model state failed validation.") from None
    config = configuration(model)
    fitted_config = document.get("configuration") if isinstance(document, dict) else None
    if (not isinstance(document, dict) or document.get("schema_version") != 1
            or config.get("artifact_format") != "sentinel-model-state-v1"
            or not isinstance(fitted_config, dict) or fitted_config != config.get("configuration")
            or document.get("lineage") != config.get("lineage")
            or not isinstance(document.get("state"), dict) or document.get("classes") != [0, 1, 2]
            or fitted_config.get("algorithm") != model["algorithm"]):
        raise Problem(409, "MODEL_FORMAT_INVALID", "The model state does not match its fitted configuration.")
    return document


def freeze(store, conn, tenant, actor, key, model_id, expected_hash):
    operation = "freeze_model"
    digest = request_hash({"id": str(model_id), "expected_artifact_sha256": expected_hash})
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous
    model = model_input(conn, tenant, model_id)
    if model["artifact_sha256"] != expected_hash:
        raise Problem(409, "ARTIFACT_HASH_MISMATCH", "Refresh the candidate before freezing its artifact.")
    fitted_state(store, tenant, model)
    if model["frozen_at"] is None:
        conn.execute("""
            UPDATE sentinel_models SET frozen_at = clock_timestamp(), configuration_sha256 = %s
            WHERE tenant_id = %s AND id = %s
        """, (request_hash(configuration(model)), tenant, model_id))
        audit(conn, tenant, actor, operation, "model", model_id)
        emit(conn, tenant, "registry.updated", {"model_id": str(model_id)})
    elif not model["configuration_sha256"]:
        raise Problem(409, "MODEL_FREEZE_UNVERIFIABLE", "The prior freeze has no verifiable configuration hash.")
    body = jsonable_encoder(read_records(conn, tenant, "models", record=model_id))
    record_submission(conn, tenant, actor, operation, key, digest, 200, body)
    return body


def model_descriptor(model):
    state_hash = model["configuration_sha256"]
    if not model["frozen_at"] or state_hash != request_hash(configuration(model)):
        raise Problem(409, "MODEL_NOT_FROZEN", "Freeze the fitted model configuration before release evaluation.")
    return {"id": str(model["id"]), "artifact_sha256": model["artifact_sha256"], "configuration_sha256": state_hash}


def split_context(conn, tenant, split_id):
    split = split_input(conn, tenant, split_id)
    dataset = dataset_input(conn, tenant, split["dataset_id"])
    feature = feature_input(conn, tenant, UUID(split["counts"]["feature_set_id"]))
    if feature["dataset_id"] != dataset["id"] or feature["source_sha256"] != dataset["source_sha256"]:
        raise Problem(409, "SPLIT_FEATURE_MISMATCH", "The split no longer matches its frozen feature lineage.")
    return split, dataset, feature


def final_partition(store, tenant, split):
    try:
        path = read_artifact(store, tenant, split["assignments_file_id"], split["assignment_sha256"], "json")
        manifest = read_json(path)
    except FileNotFoundError:
        raise Problem(409, "SPLIT_ARTIFACT_UNAVAILABLE", "Restore the original split assignment file.") from None
    holdout = {item["cycle_key"]: item["canonical_group_sha256"] for item in manifest["assignments"]
               if item["validation_fold"] is None}
    if not holdout:
        raise Problem(409, "HOLDOUT_EMPTY", "The split does not contain held-out cycles.")
    return manifest, holdout


def lock_and_read_exposure(conn, tenant, groups):
    lock_exposure_groups(conn, tenant, SOURCE_FAMILY, groups)
    return conn.execute("""
        SELECT DISTINCT e.exposure_kind, j.status, j.attempt_count, j.max_attempts
        FROM sentinel_evaluation_exposures e
        LEFT JOIN job_runs j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
        WHERE e.tenant_id = %s AND e.source_family_key = %s AND e.canonical_group_sha256 = ANY(%s)
    """, (tenant, SOURCE_FAMILY, sorted(groups))).fetchall()


def can_retry(status, attempts, limit):
    return status == "failed" and attempts < limit


def require_inspectable(exposures):
    if any(row["exposure_kind"] == "final" and (row["status"] in ("queued", "running")
           or can_retry(row["status"], row["attempt_count"], row["max_attempts"])) for row in exposures):
        raise Problem(409, "HOLDOUT_RESERVED", "Inspection is sealed while the reserved evaluation can still run.")


def record_exposure(conn, tenant, actor, groups, kind, provenance, job=None, bundle_hash=None):
    conn.execute("""
        INSERT INTO sentinel_evaluation_exposures (tenant_id, source_family_key, canonical_group_sha256,
            exposure_kind, job_id, recorded_by, evaluation_bundle_sha256, provenance)
        SELECT %s, %s, group_hash, %s, %s, %s, %s, %s FROM unnest(%s::text[]) AS groups(group_hash)
    """, (tenant, SOURCE_FAMILY, kind, job, actor, bundle_hash, Jsonb(provenance), sorted(groups)))


def consume_split(conn, tenant, split_id):
    conn.execute("UPDATE sentinel_split_protocols SET holdout_state = 'consumed' WHERE tenant_id = %s AND id = %s",
                 (tenant, split_id))


def schedule_evaluation(store, conn, tenant, actor, key, model_id, data):
    operation = EVALUATION_KIND
    digest = request_hash({"model_id": str(model_id), **data})
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous

    split, dataset, feature = split_context(conn, tenant, UUID(data["split_protocol_id"]))
    manifest, holdout = final_partition(store, tenant, split)
    baseline_ids = [UUID(item) for item in data["baseline_model_ids"]]
    if model_id in baseline_ids:
        raise Problem(422, "BASELINE_EQUALS_SELECTED", "Choose baselines distinct from the selected model.")
    models = [model_input(conn, tenant, item) for item in [model_id, *baseline_ids]]
    descriptors = [model_descriptor(model) for model in models]
    for model in models:
        lineage = model["model_card"]["lineage"]
        if (model["profile_id"] != dataset["profile_id"] or model["extractor_version"] != feature["extractor_version"]
                or lineage["target"] != "pump_leakage_0_1_2" or lineage["feature_profile"] != manifest["feature_profile"]
                or lineage["predictors"] != manifest["predictor_columns"]):
            raise Problem(409, "EVALUATION_FEATURE_MISMATCH", "The frozen models must share the evaluation feature contract.")

    groups = set(holdout.values())
    exposures = lock_and_read_exposure(conn, tenant, groups)
    confirmatory = data["scope"] == "confirmatory"
    if confirmatory:
        if split["holdout_state"] != "sealed" or exposures:
            raise Problem(409, "HOLDOUT_ALREADY_EXPOSED", "These groups have prior exposure or a final reservation.")
        if (data["external_exposure"]["status"] != "none_declared" or dataset["provenance"] != "reference_uci447"
                or any(model["validation_scope"] != "single_reference_rig" for model in models)):
            raise Problem(409, "EXPLORATORY_REQUIRED", "Source lineage or declared external exposure requires exploratory scope.")
        if not all(manifest["support"]["holdout"]):
            raise Problem(409, "HOLDOUT_CLASS_SUPPORT", "Confirmatory evaluation requires held-out support for all three classes.")
        if len(groups) != len(holdout):
            raise Problem(409, "HOLDOUT_DUPLICATE_GROUPS", "Confirmatory evaluation requires one cycle per native group.")
    else:
        require_inspectable(exposures)

    bundle = {"protocol": SCORING_PROTOCOL, "measures": MEASURES, "selected_model": descriptors[0],
              "baselines": descriptors[1:], "source_sha256": dataset["source_sha256"],
              "source_family": SOURCE_FAMILY, "source_provenance": dataset["provenance"],
              "feature_set_id": str(feature["id"]), "feature_sha256": feature["file_sha256"],
              "assignment_sha256": split["assignment_sha256"], "holdout_groups": sorted(groups), **data}
    bundle_hash = request_hash(bundle)
    job, evaluation = uuid4(), uuid4()
    enqueue(conn, tenant, actor, job, operation, dataset["id"], evaluation,
            extra_payload={"evaluation_bundle": bundle})
    conn.execute("""
        INSERT INTO sentinel_evaluations (id, tenant_id, model_id, split_protocol_id, job_id, scope, limitations,
            bundle_sha256)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    """, (evaluation, tenant, model_id, split["id"], job, data["scope"], data["limitations"], bundle_hash))
    provenance = {"source_sha256": dataset["source_sha256"], "split_sha256": split["assignment_sha256"],
                  "evaluation_id": str(evaluation), "scope": data["scope"]}
    if confirmatory:
        record_exposure(conn, tenant, actor, groups, "final", provenance, job, bundle_hash)
    else:
        record_exposure(conn, tenant, actor, groups, "inspection", provenance, job)
        consume_split(conn, tenant, split["id"])
    return receipt(conn, tenant, actor, operation, key, digest, job, "evaluation", evaluation)


def inspect_holdout(store, conn, tenant, actor, key, split_id, reason):
    operation = "inspect_holdout"
    digest = request_hash({"split_protocol_id": str(split_id), "reason": reason})
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous
    split, dataset, _ = split_context(conn, tenant, split_id)
    _, holdout = final_partition(store, tenant, split)
    groups = set(holdout.values())
    require_inspectable(lock_and_read_exposure(conn, tenant, groups))
    record_exposure(conn, tenant, actor, groups, "inspection",
                    {"split_sha256": split["assignment_sha256"], "reason": reason})
    consume_split(conn, tenant, split_id)
    source = label_source(conn, tenant, dataset)
    body = {"split_protocol_id": str(split_id), "holdout_state": "consumed", "labels": [
        {"cycle_key": row.source_cycle_key, "label": row.source_pump_leakage}
        for row in source.cycles if row.source_cycle_key in holdout
    ]}
    record_submission(conn, tenant, actor, operation, key, digest, 200, body)
    audit(conn, tenant, actor, operation, "split_protocol", split_id)
    emit(conn, tenant, "registry.updated", {"split_protocol_id": str(split_id)})
    return body


EVALUATION_SELECT = """
    SELECT e.id, e.model_id, e.split_protocol_id, e.job_id, e.scope, NULLIF(e.metrics, '{}'::jsonb) AS metrics,
           e.limitations, e.bundle_sha256 AS evaluation_bundle_sha256, e.baseline_results, e.runtime,
           j.status AS job_status, j.attempt_count, j.max_attempts,
           j.payload->'evaluation_bundle'->'external_exposure' AS external_exposure,
           j.payload->'evaluation_bundle'->'baselines' AS baselines
    FROM sentinel_evaluations e JOIN job_runs j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
"""


def evaluation_view(row):
    baselines = row.pop("baselines")
    row["can_retry"] = can_retry(row["job_status"], row.pop("attempt_count"), row.pop("max_attempts"))
    if row["metrics"] is None:
        row["baseline_results"] = [{"model_id": model["id"], "metrics": None} for model in baselines]
    row["warning"] = EXPLORATORY_WARNING if row["scope"] == "exploratory" else None
    return row


def read_evaluations(conn, tenant, *, record=None, model=None, cursor=None, limit=25):
    if record is not None:
        row = conn.execute(f"""
            {EVALUATION_SELECT} WHERE e.tenant_id = %s AND e.id = %s AND e.bundle_sha256 IS NOT NULL
        """, (tenant, record)).fetchone()
        if row is None:
            raise not_found()
        return evaluation_view(row)
    read_records(conn, tenant, "models", record=model)
    rows = conn.execute(f"""
        {EVALUATION_SELECT} WHERE e.tenant_id = %s AND e.model_id = %s AND e.bundle_sha256 IS NOT NULL
            AND (%s::uuid IS NULL OR e.id > %s)
        ORDER BY e.id LIMIT %s
    """, (tenant, model, cursor, cursor, limit + 1)).fetchall()
    return {"items": [evaluation_view(row) for row in rows[:limit]],
            "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def retry_evaluation(conn, tenant, actor, key, evaluation_id, reason):
    operation = "retry_evaluation"
    digest = request_hash({"evaluation_id": str(evaluation_id), "reason": reason})
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous
    row = conn.execute("""
        SELECT j.id, j.status, j.payload, j.attempt_count, j.max_attempts
        FROM sentinel_evaluations e JOIN job_runs j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
        WHERE e.tenant_id = %s AND e.id = %s AND e.bundle_sha256 IS NOT NULL AND j.kind = %s
        FOR UPDATE OF j
    """, (tenant, evaluation_id, EVALUATION_KIND)).fetchone()
    if row is None:
        raise not_found()
    if not can_retry(row["status"], row["attempt_count"], row["max_attempts"]):
        raise Problem(409, "EVALUATION_RETRY_UNAVAILABLE", "Only a failed evaluation with attempts remaining can resume.")
    conn.execute("""
        UPDATE job_runs SET status = 'queued', progress = 0, progress_detail = %s, error_code = NULL,
            available_at = clock_timestamp(), updated_at = clock_timestamp()
        WHERE tenant_id = %s AND id = %s
    """, (Jsonb({"stage": "Awaiting evaluation retry"}), tenant, row["id"]))
    job_event(conn, tenant, row["id"], row["payload"]["dataset_id"], "queued")
    return receipt(conn, tenant, actor, operation, key, digest, row["id"], "evaluation", evaluation_id)


DEPLOYMENT_FIELDS = """
    id, asset_id, model_id, evaluation_id, previous_deployment_id, rollback_target_id,
    reason, activated_by, activated_at, retired_at
"""


def deployment_view(row, scope):
    return {**row, "evaluation_scope": scope, "warning": EXPLORATORY_WARNING if scope == "exploratory" else None}


def asset_profile(conn, tenant, asset):
    row = conn.execute("""
        SELECT profile_id, archived_at FROM sentinel_assets WHERE tenant_id = %s AND id = %s
    """, (tenant, asset)).fetchone()
    if row is None:
        raise not_found()
    return row


def deployments(conn, tenant, asset, cursor, limit):
    asset_profile(conn, tenant, asset)
    rows = conn.execute(f"""
        SELECT d.*, e.scope FROM (SELECT {DEPLOYMENT_FIELDS} FROM sentinel_deployments
            WHERE tenant_id = %s AND asset_id = %s AND (%s::uuid IS NULL OR id > %s)
            ORDER BY id LIMIT %s) d
        JOIN sentinel_evaluations e ON e.tenant_id = %s AND e.id = d.evaluation_id
        ORDER BY d.id
    """, (tenant, asset, cursor, cursor, limit + 1, tenant)).fetchall()
    return {"items": [deployment_view(row, row.pop("scope")) for row in rows[:limit]],
            "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def activate(store, conn, tenant, actor, key, asset, data, *, rollback=False):
    operation = "rollback" if rollback else "promote"
    digest = request_hash({"asset_id": str(asset), **data})
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous

    asset_row = asset_profile(conn, tenant, asset)
    target = None
    if rollback:
        target = UUID(data["previous_deployment_id"])
        prior = conn.execute("""
            SELECT model_id, evaluation_id, retired_at FROM sentinel_deployments
            WHERE tenant_id = %s AND asset_id = %s AND id = %s
        """, (tenant, asset, target)).fetchone()
        if prior is None:
            raise not_found()
        if prior["retired_at"] is None:
            raise Problem(409, "ROLLBACK_TARGET_ACTIVE", "Choose a previously retired release of this asset.")
        model_id, evaluation_id = prior["model_id"], prior["evaluation_id"]
    else:
        model_id, evaluation_id = UUID(data["model_id"]), UUID(data["evaluation_id"])
    model = model_input(conn, tenant, model_id)
    model_descriptor(model)
    fitted_state(store, tenant, model)
    evaluation = read_evaluations(conn, tenant, record=evaluation_id)
    if evaluation["model_id"] != model_id or evaluation["job_status"] != "succeeded" or evaluation["metrics"] is None:
        raise Problem(409, "EVALUATION_NOT_RELEASE_READY", "An evaluation completed for this frozen model is required.")
    if asset_row["archived_at"] or asset_row["profile_id"] != model["profile_id"]:
        raise Problem(409, "ASSET_PROFILE_MISMATCH", "Select an active asset with the model's sensor profile.")

    # replay() takes the workspace event lock before any registry writes. The partial unique
    # index also fences a second current deployment at the database boundary.
    retired = conn.execute("""
        UPDATE sentinel_deployments SET retired_at = clock_timestamp()
        WHERE tenant_id = %s AND asset_id = %s AND retired_at IS NULL RETURNING id
    """, (tenant, asset)).fetchone()
    row = conn.execute(f"""
        INSERT INTO sentinel_deployments (tenant_id, asset_id, model_id, evaluation_id,
            previous_deployment_id, rollback_target_id, reason, activated_by, activated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp()) RETURNING {DEPLOYMENT_FIELDS}
    """, (tenant, asset, model_id, evaluation_id, retired["id"] if retired else None, target, data["reason"],
          actor)).fetchone()
    body = jsonable_encoder(deployment_view(row, evaluation["scope"]))
    record_submission(conn, tenant, actor, operation, key, digest, 201, body)
    audit(conn, tenant, actor, operation, "deployment", row["id"])
    emit(conn, tenant, "registry.updated", {"asset_id": str(asset), "deployment_id": str(row["id"]),
                                           "action": operation})
    return body
