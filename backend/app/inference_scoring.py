"""Score completed cycles with frozen numerical state and local sensitivity."""

from pathlib import Path

import numpy as np
from threadpoolctl import threadpool_limits

from backend.app.archives import ArchiveLimits
from backend.app.experiment_artifacts import digest_file, read_json, write_json
from backend.app.features import extract_archive_features
from backend.app.registry_scoring import build_class_outputs, numeric

EXPLANATION_FEATURES = 8


def feature_entry(column, value, contribution):
    return {"feature": column.name, "unit": column.unit, "value": float(value),
            "contribution": float(contribution)}


def logistic_details(x, state, class_id, columns):
    standardized = (x - state["mean"]) / state["scale"]
    contributions = standardized * np.asarray(state["coefficients"][class_id])
    shown = np.argsort(-np.abs(contributions), kind="stable")[:EXPLANATION_FEATURES]
    return {
        "method": "logistic_score_contribution",
        "features": [feature_entry(columns[i], x[i], contributions[i]) for i in shown],
        "intercept": state["intercepts"][class_id],
        "omitted_contribution": float(np.delete(contributions, shown).sum()),
        "limitations": ["Standardized feature terms contribute to the chosen class logit. They do not establish cause."],
    }


def forest_details(x, class_id, probability, columns, outputs):
    # This is a model probe; feature combinations may be physically implausible.
    indices = [i for i, column in enumerate(columns) if column.name.endswith("__mean")][:EXPLANATION_FEATURES]
    variants = np.repeat(x[None, :], len(indices), axis=0)
    variants[np.arange(len(indices)), indices] *= 0.99
    deltas = outputs(variants)[:, class_id] - probability
    return {
        "method": "perturbation_sensitivity",
        "features": [{**feature_entry(columns[i], x[i], delta), "perturbed_value": float(variants[j, i])}
                     for j, (i, delta) in enumerate(zip(indices, deltas, strict=True))],
        "limitations": ["Each listed sensor mean is moved 1% toward zero in isolation. Delta is the change in the "
                        "model's probability for the chosen class. Correlated or physically unrealistic combinations "
                        "limit interpretation."],
    }


def score_rows(batch, model, model_id):
    columns = batch.columns
    x = numeric([row.predictors for row in batch.rows], (len(batch.rows), len(columns)))
    algorithm = model["configuration"]["algorithm"]
    outputs = build_class_outputs(model, [column.name for column in columns])
    with threadpool_limits(limits=1), np.errstate(over="raise", invalid="raise", divide="raise", under="ignore"):
        scores = outputs(x)
        predicted = np.argmax(scores, axis=1)
        probabilities = scores
        if algorithm == "logistic_regression":
            shifted = np.exp(scores - scores.max(axis=1, keepdims=True))
            probabilities = shifted / shifted.sum(axis=1, keepdims=True)
        results = []
        for row, vector, choice, probs in zip(batch.rows, x, predicted, probabilities, strict=True):
            class_id = int(choice)
            if algorithm == "logistic_regression":
                details = logistic_details(vector, model["state"], class_id, columns)
            elif algorithm == "random_forest":
                details = forest_details(vector, class_id, probs[class_id], columns, outputs)
            else:
                details = {"method": "majority_class_baseline", "features": [],
                           "limitations": ["This baseline predicts the development majority and uses no sensor features."]}
            explanation = {**details, "model_id": model_id, "predicted_class": class_id, "method_version": "1"}
            results.append({"cycle_key": row.cycle_key, "predicted_class": class_id,
                            "probabilities": probs.tolist(), "explanation": explanation})
    return results


def score_archive(plan_path, workspace):
    plan = read_json(plan_path)
    path = Path(plan["archive"])
    if digest_file(path) != plan["source_sha256"]:
        return 2
    batch, _ = extract_archive_features(
        path, archive_format=plan["format"], profile=plan["profile"], extractor_version=plan["extractor_version"],
        limits=ArchiveLimits(**plan["archive_limits"]), scratch_dir=workspace,
    )
    if batch.source_sha256 != plan["source_sha256"]:
        return 2
    write_json(workspace / "result.json", score_rows(batch, plan["model"], plan["model_id"]))
    return 0
