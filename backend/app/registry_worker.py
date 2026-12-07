"""Score the immutable release bundle and publish only under the current worker lease."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID

from psycopg.types.json import Jsonb

from backend.app.development_worker import ChildNotReaped, publish, supervise
from backend.app.experiment_artifacts import read_artifact, read_json, write_json
from backend.app.experiment_inputs import read_features
from backend.app.experiment_store import label_source
from backend.app.registry_store import (
    MEASURES, SCORING_PROTOCOL, SOURCE_FAMILY, fitted_state, model_descriptor, model_input, split_context,
)
from backend.app.splits import load_split
from backend.app.validation_store import Problem, request_hash
from backend.app.worker import scope


def prepare(store, lease):
    tenant = lease.tenant
    with store.transaction() as conn:
        scope(conn, tenant)
        evaluation = conn.execute("""
            SELECT e.*, j.payload->'evaluation_bundle' AS bundle
            FROM sentinel_evaluations e JOIN job_runs j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
            WHERE e.tenant_id = %s AND e.id = %s AND e.job_id = %s
        """, (tenant, lease.record, lease.job)).fetchone()
        bundle = evaluation["bundle"]
        if (request_hash(bundle) != evaluation["bundle_sha256"] or bundle["protocol"] != SCORING_PROTOCOL
                or bundle["measures"] != MEASURES or bundle["scope"] != evaluation["scope"]
                or bundle["source_family"] != SOURCE_FAMILY
                or bundle["selected_model"]["id"] != str(evaluation["model_id"])
                or bundle["split_protocol_id"] != str(evaluation["split_protocol_id"])):
            raise ValueError("Invalid frozen bundle.")
        split, dataset, feature = split_context(conn, tenant, evaluation["split_protocol_id"])
        if (dataset["id"] != lease.dataset or dataset["provenance"] != bundle["source_provenance"]
                or dataset["source_sha256"] != bundle["source_sha256"]
                or str(feature["id"]) != bundle["feature_set_id"] or feature["file_sha256"] != bundle["feature_sha256"]
                or split["assignment_sha256"] != bundle["assignment_sha256"]):
            raise ValueError("Evaluation inputs changed after reservation.")
        descriptors = [bundle["selected_model"], *bundle["baselines"]]
        models = [model_input(conn, tenant, UUID(item["id"])) for item in descriptors]
        if [model_descriptor(model) for model in models] != descriptors:
            raise ValueError("Frozen model lineage no longer matches the bundle.")
        if evaluation["scope"] == "confirmatory":
            reservations = conn.execute("""
                SELECT canonical_group_sha256 FROM sentinel_evaluation_exposures
                WHERE tenant_id = %s AND source_family_key = %s AND exposure_kind = 'final'
                    AND job_id = %s AND evaluation_bundle_sha256 = %s
                ORDER BY canonical_group_sha256
            """, (tenant, SOURCE_FAMILY, lease.job, evaluation["bundle_sha256"])).fetchall()
            if [row["canonical_group_sha256"] for row in reservations] != bundle["holdout_groups"]:
                raise ValueError("Confirmatory reservations do not match this bundle.")
        source = label_source(conn, tenant, dataset)

    batch = read_features(store, tenant, feature)
    path = read_artifact(store, tenant, split["assignments_file_id"], split["assignment_sha256"], "json")
    manifest = load_split(path.read_bytes(), batch, source)
    final = {item.cycle_key: item.canonical_group_sha256 for item in manifest.assignments
             if item.validation_fold is None}
    if sorted(set(final.values())) != bundle["holdout_groups"]:
        raise ValueError("Rebuilt split does not match the reserved holdout groups.")
    labels = {cycle.source_cycle_key: cycle.source_pump_leakage for cycle in source.cycles}
    rows = [(row.predictors, labels[row.cycle_key]) for row in batch.rows if row.cycle_key in final]
    states = [fitted_state(store, tenant, model) for model in models]
    return dataset["max_seconds"], {
        "rows": rows, "models": states, "predictors": list(manifest.predictor_columns),
        "cycle_count": len(rows), "group_count": len(set(final.values())),
        "split_limitations": list(manifest.limitations),
    }


def save_results(conn, lease, report):
    evaluation = conn.execute("""
        SELECT e.scope, e.split_protocol_id, j.payload->'evaluation_bundle'->'baselines' AS baselines
        FROM sentinel_evaluations e JOIN job_runs j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
        WHERE e.tenant_id = %s AND e.id = %s AND e.job_id = %s
    """, (lease.tenant, lease.record, lease.job)).fetchone()
    selected, *results = report["metrics"]
    baselines = [{"model_id": model["id"], "metrics": stats}
                 for model, stats in zip(evaluation["baselines"], results, strict=True)]
    conn.execute("""
        UPDATE sentinel_evaluations SET metrics = %s, baseline_results = %s, runtime = %s
        WHERE tenant_id = %s AND id = %s AND job_id = %s
    """, (Jsonb(selected), Jsonb(baselines), Jsonb(report["runtime"]), lease.tenant, lease.record, lease.job))
    if evaluation["scope"] == "confirmatory":
        conn.execute("""
            UPDATE sentinel_split_protocols SET holdout_state = 'evaluated'
            WHERE tenant_id = %s AND id = %s AND holdout_state = 'sealed'
        """, (lease.tenant, evaluation["split_protocol_id"]))
    return {"evaluation_id": str(lease.record)}


def run_evaluation(store, lease):
    started = monotonic()
    try:
        seconds, plan = prepare(store, lease)
        with TemporaryDirectory(prefix="evaluation-", dir=store.artifacts) as scratch:
            workspace = Path(scratch)
            write_json(workspace / "input.json", plan)
            count = len(plan["models"])
            error = supervise(store, lease, workspace, started + seconds, count, 1)
            if error is not None:
                return publish(store, lease, error=error)
            report = read_json(workspace / "result.json")
            report["runtime"]["supervised_wall_seconds"] = monotonic() - started
            return publish(store, lease, total=count, save=lambda conn: save_results(conn, lease, report))
    except ChildNotReaped:
        return False
    except Problem as error:
        return publish(store, lease, error=error.code)
    except (ValueError, OSError, KeyError, TypeError):
        return publish(store, lease, error="EVALUATION_INPUT_OR_STORAGE_FAILED")
