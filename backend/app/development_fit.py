"""Fit and report on the development projection in an isolated child process."""

from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
from time import perf_counter, process_time

import numpy as np
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_info, threadpool_limits
import warnings

from backend.app.experiment_artifacts import write_json

CLASSES = (0, 1, 2)
LATENCY_SAMPLES_PER_FOLD = 20


def estimator(config, seed):
    algorithm = config["algorithm"]
    if algorithm == "dummy":
        return DummyClassifier(strategy="most_frequent")
    if algorithm == "logistic_regression":
        return make_pipeline(StandardScaler(), LogisticRegression(
            C=config["regularization_c"], max_iter=300, solver="lbfgs",
        ))
    return RandomForestClassifier(n_estimators=config["n_estimators"], max_depth=config["max_depth"],
                                  random_state=seed, n_jobs=1)


def peak_memory_mb():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class ProcessMemory(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("page_faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    "peak_working_set", "working_set", "peak_paged_pool", "paged_pool",
                    "peak_nonpaged_pool", "nonpaged_pool", "pagefile", "peak_pagefile",
                )
            ]

        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        get_memory = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        get_memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessMemory), wintypes.DWORD)
        memory = ProcessMemory()
        memory.cb = ctypes.sizeof(memory)
        if get_memory(kernel.GetCurrentProcess(), ctypes.byref(memory), memory.cb):
            return memory.peak_working_set / 2**20
        return None
    import resource
    size = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return size / (2**20 if platform.system() == "Darwin" else 1024)


def classification_metrics(actual, predictions):
    matrix = confusion_matrix(actual, predictions, labels=CLASSES)
    result = []
    for label in CLASSES:
        hit = int(matrix[label, label])
        support = int(matrix[label, :].sum())
        predicted = int(matrix[:, label].sum())
        result.append({"class_id": label, "support": support,
                       "precision": hit / predicted if predicted else None,
                       "recall": hit / support if support else None,
                       "f1": (2 * hit / (support + predicted)) if support else None})
    supported = [item for item in result if item["support"]]
    return {
        "macro_f1": sum(c["f1"] for c in supported) / len(supported),
        "balanced_accuracy": sum(c["recall"] for c in supported) / len(supported),
        "class_metrics": result, "confusion_matrix": matrix.tolist(), "cycle_count": len(actual),
        "warnings": ["At least one class has no validation support. Macro averages use supported classes."]
        if len(supported) < len(CLASSES) else [],
    }


def metrics(actual, predictions, timings):
    return {**classification_metrics(actual, predictions),
            "latency_ms_p95": float(np.percentile(timings, 95)), "peak_memory_mb": peak_memory_mb()}


def learned_state(model, algorithm):
    # This is declarative numerical state. It contains no Python objects or instructions to execute.
    if algorithm == "dummy":
        return {"class_prior": model.class_prior_.tolist()}
    if algorithm == "logistic_regression":
        scaler, logistic = (step[1] for step in model.steps)
        return {"mean": scaler.mean_.tolist(), "scale": scaler.scale_.tolist(),
                "coefficients": logistic.coef_.tolist(), "intercepts": logistic.intercept_.tolist()}
    return {"trees": [
        {"left": tree.children_left.tolist(), "right": tree.children_right.tolist(),
         "feature": tree.feature.tolist(), "threshold": tree.threshold.tolist(),
         "class_values": tree.value[:, 0, :].tolist()}
        for tree in (item.tree_ for item in model.estimators_)
    ]}


def fit(model, features, labels):
    start_wall, start_cpu = perf_counter(), process_time()
    with warnings.catch_warnings(record=True) as observed:
        warnings.simplefilter("always", ConvergenceWarning)
        # Catch arithmetic overflow instead of silently persisting invalid transforms or weights.
        with np.errstate(over="raise", invalid="raise"):
            model.fit(features, labels)
    return {"wall_seconds": perf_counter() - start_wall, "cpu_seconds": process_time() - start_cpu,
            "convergence_warning": any(issubclass(w.category, ConvergenceWarning) for w in observed)}


def run(input_path, workspace):
    start_wall, start_cpu = perf_counter(), process_time()
    plan = json.loads(input_path.read_bytes())
    data = plan["rows"]
    x = np.asarray([row["features"] for row in data], dtype=np.float64)
    y = np.asarray([row["label"] for row in data])
    fold_ids = np.asarray([row["fold"] for row in data])
    fold_count = plan["cv_folds"]
    if (set(fold_ids) != set(range(fold_count)) or x.shape != (len(y), len(plan["lineage"]["predictors"]))
            or not np.isfinite(x).all()
            or any(set(y[fold_ids != fold]) != set(CLASSES) for fold in range(fold_count))):
        raise ValueError("Development folds require finite approved predictors and support for all training classes.")

    runtime = {"system": platform.system(), "architecture": platform.machine(),
               "cpu": os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor() or None,
               "logical_cpus": os.cpu_count(), "python": platform.python_version(),
               "packages": {name: version(name) for name in ("numpy", "scikit-learn", "scipy", "threadpoolctl")},
               "fit_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
    results = []
    completed = 0
    with threadpool_limits(limits=plan["budget"]["cpu_threads"]):
        runtime["native_threadpools"] = [{k: pool[k] for k in ("internal_api", "num_threads")}
                                         for pool in threadpool_info()]
        for index, config in enumerate(plan["candidates"]):
            folds, mistakes, all_timings = [], [], []
            oof = np.empty(len(y), dtype=int)
            for fold in range(fold_count):
                validation = np.flatnonzero(fold_ids == fold)
                training = fold_ids != fold
                model = estimator(config, plan["seed"])
                usage = fit(model, x[training], y[training])
                predicted = model.predict(x[validation])
                oof[validation] = predicted
                timings = []
                for row in validation[:LATENCY_SAMPLES_PER_FOLD]:
                    start = perf_counter()
                    model.predict(x[row:row + 1])
                    timings.append((perf_counter() - start) * 1000)
                all_timings.extend(timings)
                measured = metrics(y[validation], predicted, timings)
                folds.append({"fold": fold, "training_class_support": np.bincount(y[training], minlength=3).tolist(),
                              "metrics": measured, "fit": usage})
                mistakes.extend({"cycle": data[i]["cycle"], "fold": fold, "actual": int(y[i]),
                                 "predicted": int(oof[i])} for i in validation if y[i] != oof[i])
                completed += 1
                (workspace / f"step-{completed}").touch()

            model = estimator(config, plan["seed"])
            refit = fit(model, x, y)
            write_json(workspace / f"candidate-{index}.json", {
                "schema_version": 1, "configuration": config, "lineage": plan["lineage"],
                "classes": model.classes_.tolist(), "runtime": runtime, "state": learned_state(model, config["algorithm"]),
            })
            summary = metrics(y, oof, all_timings)
            if refit["convergence_warning"] or any(item["fit"]["convergence_warning"] for item in folds):
                summary["warnings"].append("One or more fits reached the solver convergence limit.")
            results.append({"configuration": config, "metrics": summary, "folds": folds, "mistakes": mistakes,
                            "development_refit": refit, "latency_samples": len(all_timings),
                            "fold_macro_f1_std": float(np.std([item["metrics"]["macro_f1"] for item in folds])),
                            "fold_balanced_accuracy_std": float(np.std([
                                item["metrics"]["balanced_accuracy"] for item in folds
                            ]))})
            completed += 1
            (workspace / f"step-{completed}").touch()

    write_json(workspace / "result.json", {
        "lineage": plan["lineage"], "runtime": runtime, "budget": plan["budget"], "candidates": results,
        "usage": {"wall_seconds": perf_counter() - start_wall, "cpu_seconds": process_time() - start_cpu,
                  "peak_memory_mb": peak_memory_mb(), "fits": completed},
    })
