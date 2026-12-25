"""Subprocess entry point for bounded feature extraction and model fitting."""

from pathlib import Path
import sys

from backend.app.experiment_artifacts import digest_file, read_json
from backend.app.supervisor import watch_worker


def extract(plan, workspace):
    from backend.app.archives import ArchiveLimits
    from backend.app.experiment_inputs import write_features
    from backend.app.features import extract_archive_features

    path = Path(plan["archive"])
    if digest_file(path) != plan["source_sha256"]:
        return 2
    batch, _ = extract_archive_features(
        path, archive_format=plan["format"], profile=plan["profile"], extractor_version=plan["extractor_version"],
        limits=ArchiveLimits(**plan["archive_limits"]), scratch_dir=workspace,
    )
    if batch.source_sha256 != plan["source_sha256"]:
        return 2
    write_features(workspace / "features.parquet", batch)
    (workspace / "step-1").touch()
    return 0


def main():
    kind, folder = sys.argv[1:]
    workspace = Path(folder)
    plan = workspace / "input.json"
    try:
        if kind == "extract_features":
            return extract(read_json(plan), workspace)
        if kind == "development_experiment":
            from backend.app.development_fit import run
            run(plan, workspace)
            return 0
        if kind == "release_evaluation":
            from backend.app.registry_scoring import score_bundle
            score_bundle(plan, workspace)
            return 0
        if kind == "inference_batch":
            from backend.app.inference_scoring import score_archive
            return score_archive(plan, workspace)
        if kind == "monitoring_run":
            from backend.app.monitoring_statistics import run
            return run(plan, workspace)
    except (ValueError, FloatingPointError):
        return 3
    except Exception:
        return 1
    return 1


if __name__ == "__main__":
    watch_worker()
    sys.exit(main())
