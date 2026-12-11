"""Evaluate locally generated numerical artifacts without fitting or deserializing code."""

from hashlib import sha256
from importlib.metadata import version
import os
from pathlib import Path
import platform
from time import perf_counter, process_time

import numpy as np
from threadpoolctl import threadpool_limits

from backend.app.development_fit import CLASSES, LATENCY_SAMPLES_PER_FOLD, metrics
from backend.app.experiment_artifacts import read_json, write_json


def numeric(values, shape):
    array = np.asarray(values, dtype=np.float64)
    if array.shape != shape or not np.isfinite(array).all():
        raise ValueError("Invalid numerical model state.")
    return array


def tree_state(tree, width, depth):
    count = len(tree["left"])
    if not 1 <= count <= 2 ** (depth + 1) - 1:
        raise ValueError("Tree exceeds the frozen depth budget.")
    left, right, feature = (np.asarray(tree[key]) for key in ("left", "right", "feature"))
    if any(v.shape != (count,) or v.dtype.kind not in "iu" for v in (left, right, feature)):
        raise ValueError("Invalid tree node indices.")
    leaf = left == -1
    nodes = np.flatnonzero(~leaf)
    if (np.any(right[leaf] != -1) or np.any(left[nodes] <= nodes) or np.any(right[nodes] <= nodes)
            or np.any(left[nodes] >= count) or np.any(right[nodes] >= count)
            or np.any(feature[nodes] < 0) or np.any(feature[nodes] >= width)):
        raise ValueError("Invalid tree edges or predictors.")
    threshold = numeric(tree["threshold"], (count,))
    classes = numeric(tree["class_values"], (count, len(CLASSES)))
    mass = classes.sum(axis=1, keepdims=True)
    if np.any(classes < 0) or np.any(mass <= 0):
        raise ValueError("Tree votes require nonnegative class mass.")
    return left, right, feature, leaf, threshold, classes / mass


def build_class_outputs(model, predictors):
    if model["classes"] != list(CLASSES) or model["lineage"]["predictors"] != predictors:
        raise ValueError("Frozen model predictors or classes do not match.")
    state, config = model["state"], model["configuration"]
    width, class_count = len(predictors), len(CLASSES)
    if config["algorithm"] == "dummy":
        prior = numeric(state["class_prior"], (class_count,))
        if np.any(prior < 0) or not np.isclose(prior.sum(), 1):
            raise ValueError("Invalid class prior.")
        votes = np.eye(class_count)[int(np.argmax(prior))]
        return lambda x: np.broadcast_to(votes, (len(x), class_count))
    if config["algorithm"] == "logistic_regression":
        mean = numeric(state["mean"], (width,))
        scale = numeric(state["scale"], (width,))
        coef = numeric(state["coefficients"], (class_count, width))
        intercept = numeric(state["intercepts"], (class_count,))
        if np.any(scale <= 0):
            raise ValueError("Frozen scaler must have positive scales.")
        return lambda x: ((x - mean) / scale) @ coef.T + intercept
    if config["algorithm"] != "random_forest":
        raise ValueError("Unsupported frozen estimator.")
    count, depth = config["n_estimators"], config["max_depth"]
    if not 10 <= count == len(state["trees"]) <= 128 or not 1 <= depth <= 8:
        raise ValueError("Forest exceeds its frozen resource budget.")
    trees = [tree_state(tree, width, depth) for tree in state["trees"]]

    def predict(x):
        # sklearn forests compare float32 input values against float64 thresholds.
        x = x.astype(np.float32)
        votes = np.zeros((len(x), class_count))
        for left, right, feature, leaf, threshold, probabilities in trees:
            node = np.zeros(len(x), dtype=int)
            for _ in range(depth):
                rows = np.flatnonzero(~leaf[node])
                current = node[rows]
                node[rows] = np.where(x[rows, feature[current]] <= threshold[current],
                                      left[current], right[current])
            if not leaf[node].all():
                raise ValueError("Tree traversal exceeded the frozen depth.")
            votes += probabilities[node]
        return votes / count

    return predict


def build_scorer(model, predictors):
    outputs = build_class_outputs(model, predictors)
    return lambda x: np.argmax(outputs(x), axis=1)


def score_bundle(input_path, workspace):
    start_wall, start_cpu = perf_counter(), process_time()
    plan = read_json(input_path)
    predictors = plan["predictors"]
    rows, targets = zip(*plan["rows"])
    x = numeric(rows, (len(targets), len(predictors)))
    if any(type(label) is not int or label not in CLASSES for label in targets):
        raise ValueError("Held-out targets must be pump leakage classes 0, 1 or 2.")
    results = []
    with threadpool_limits(limits=1), np.errstate(over="raise", invalid="raise", divide="raise"):
        for index, model in enumerate(plan["models"], 1):
            predict = build_scorer(model, predictors)
            predicted = predict(x)
            timings = []
            for row in x[:LATENCY_SAMPLES_PER_FOLD]:
                start = perf_counter()
                predict(row[None, :])
                timings.append((perf_counter() - start) * 1000)
            result = metrics(targets, predicted, timings)
            result["warnings"].extend(plan["split_limitations"])
            if plan["group_count"] != plan["cycle_count"]:
                result["warnings"].append("Duplicate native groups are present. Cycle-level counts include aliases.")
            results.append(result)
            (workspace / f"step-{index}").touch()
    write_json(workspace / "result.json", {"metrics": results, "runtime": {
        "system": platform.system(), "architecture": platform.machine(),
        "cpu": os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor() or None,
        "logical_cpus": os.cpu_count(), "python": platform.python_version(),
        "packages": {name: version(name) for name in ("numpy", "scikit-learn", "threadpoolctl")},
        "scorer_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "cpu_threads": 1, "wall_seconds": perf_counter() - start_wall, "cpu_seconds": process_time() - start_cpu,
        "canonical_groups": plan["group_count"], "latency_samples_per_model": len(timings),
    }})
