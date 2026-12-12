"""Compute descriptive distributions and accepted-label performance from pinned inputs."""

from collections import Counter
from pathlib import Path

import numpy as np

from backend.app.archives import ArchiveLimits
from backend.app.development_fit import classification_metrics
from backend.app.experiment_artifacts import digest_file, read_json, write_json
from backend.app.experiment_inputs import read_feature_file
from backend.app.features import extract_archive_features
from backend.app.monitoring_store import MIN_DISTRIBUTION_CYCLES, PRESSURE_OFFSET


def development_rows(batch, manifest, cycle_count):
    if (manifest["source_sha256"] != batch.source_sha256 or manifest["feature_profile"] != batch.profile
            or manifest["extractor_version"] != batch.extractor_version
            or manifest["predictor_columns"] != [column.name for column in batch.columns]):
        raise ValueError("Reference artifact and split schemas differ.")
    assignments = {item["cycle_key"]: item for item in manifest["assignments"]}
    if (len(assignments) != len(manifest["assignments"]) or len(assignments) != len(batch.rows)
            or any(row.cycle_key not in assignments or
                   row.canonical_group_sha256 != assignments[row.cycle_key]["canonical_group_sha256"]
                   for row in batch.rows)):
        raise ValueError("Reference feature rows and split assignments differ.")
    rows = [row.predictors for row in batch.rows if assignments[row.cycle_key]["validation_fold"] is not None]
    if not rows or len(rows) != cycle_count:
        raise ValueError("Reference development count differs from the frozen lineage.")
    return np.asarray(rows)


def histogram(batch, reference):
    combined = np.concatenate((batch, reference))
    if not combined.size:
        return None
    low, high = float(combined.min()), float(combined.max())
    if low == high:
        return {"edges": [low, high], "batch": [len(batch)], "reference": [len(reference)]}
    # Weighted endpoints avoid overflowing high - low. Collapse repeated float64 edges.
    weights = np.linspace(0, 1, 11)
    edges = np.unique(low * (1 - weights) + high * weights)
    return {"edges": edges.tolist(), "batch": np.histogram(batch, bins=edges)[0].tolist(),
            "reference": np.histogram(reference, bins=edges)[0].tolist()}


def ks_distance(batch, reference):
    points = np.sort(np.concatenate((batch, reference)))
    batch_rank = np.searchsorted(np.sort(batch), points, side="right")
    reference_rank = np.searchsorted(np.sort(reference), points, side="right")
    return float(np.max(np.abs(batch_rank / len(batch) - reference_rank / len(reference))))


def distribution(column, batch, reference):
    ref_finite = reference[np.isfinite(reference)]
    data = np.array([]) if batch is None else batch[np.isfinite(batch)]
    status, distance = "incompatible", None
    if batch is not None:
        status = "insufficient_samples"
        if min(len(data), len(ref_finite)) >= MIN_DISTRIBUTION_CYCLES:
            status, distance = "available", ks_distance(data, ref_finite)
    return {
        "feature": column.name, "unit": column.unit, "status": status, "ks_statistic": distance,
        "batch_count": len(data) if batch is not None else None, "reference_count": len(ref_finite),
        "batch_missing_fraction": 1 - len(data) / len(batch) if batch is not None and len(batch) else None,
        "reference_missing_fraction": 1 - len(ref_finite) / len(reference) if len(reference) else None,
        "histogram": histogram(data, ref_finite) if batch is not None else None,
    }


def performance(predictions):
    labels = [row for row in predictions if row["target"] is not None]
    coverage = {
        "sources": [{"source": source, "count": count} for source, count in
                    sorted(Counter(row["source"] for row in labels).items())],
        "median_review_seconds": float(np.median([row["review_seconds"] for row in labels])) if labels else None,
        "fraction": len(labels) / len(predictions) if predictions else None,
        "as_of": predictions[0]["snapshot_at"],
    }
    if not labels:
        return 0, None, coverage
    actual = [row["target"] for row in labels]
    predicted = [row["predicted_class"] for row in labels]
    result = classification_metrics(actual, predicted)
    correct = sum(target == choice for target, choice in zip(actual, predicted, strict=True))
    result.update(accuracy=correct / len(labels), correct_count=correct)
    return len(labels), result, coverage


def run(plan_path, workspace):
    plan = read_json(plan_path)
    archive = Path(plan["archive"])
    if digest_file(archive) != plan["source_sha256"]:
        return 2
    feature = plan["feature"]
    feature_path, split_path = Path(plan["feature_path"]), Path(plan["split_path"])
    if digest_file(feature_path) != feature["file_sha256"] or digest_file(split_path) != plan["reference"]["split_sha256"]:
        return 2
    reference = read_feature_file(feature_path, feature)
    development = development_rows(reference, read_json(split_path), plan["reference"]["cycle_count"])
    compatible = not plan["compatibility_codes"]
    batch_data = None
    predictions = plan["predictions"]
    if compatible:
        extracted, _ = extract_archive_features(
            archive, archive_format=plan["format"], profile=plan["profile"], extractor_version=plan["extractor_version"],
            limits=ArchiveLimits(**plan["archive_limits"]), scratch_dir=workspace,
        )
        if extracted.source_sha256 != plan["source_sha256"]:
            return 2
        rows = {row.cycle_key: row.predictors for row in extracted.rows}
        keys = [row["source_cycle_key"] for row in predictions]
        if rows.keys() != set(keys) or len(rows) != len(keys) or extracted.columns != reference.columns:
            raise ValueError("Extracted features do not match the successful inference batch.")
        batch_data = np.array([rows[key] for key in keys])
        if plan["perturbation"] == PRESSURE_OFFSET:
            index = next(i for i, column in enumerate(reference.columns) if column.name == "PS1__mean")
            batch_data[:, index] += 1.0
    distributions = [distribution(column, batch_data[:, index] if compatible else None, development[:, index])
                     for index, column in enumerate(reference.columns)]
    count, metrics, coverage = (None, None, None) if plan["simulation"] else performance(predictions)
    write_json(workspace / "result.json", {
        "distribution_metrics": distributions, "accepted_label_count": count, "label_backed_metrics": metrics,
        "label_coverage": coverage, "quality": plan["quality"], "reference": plan["reference"],
        "limitations": plan["limitations"],
    })
    return 0
