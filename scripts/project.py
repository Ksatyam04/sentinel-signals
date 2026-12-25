"""Run the native Sentinel Signals project commands."""

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
import platform
import subprocess
import sys

from scripts.runtime import (
    DATABASE,
    DATABASE_PORT,
    LOOPBACK,
    ROOT,
    PrerequisiteError,
    capture,
    database_login,
    ensure_ignored_config,
    executable,
    inspect_database,
    read_local_config,
    runtime_database,
    runtime_versions,
)
from backend.app.migrate import MIGRATION_SOURCES


APPLICATION_MODULES = {
    "migrate": "backend.app.migrate",
    "seed": "backend.app.seed",
    "serve": "backend.app.serve",
    "worker": "backend.app.worker",
}
CONTRACTS = ("shared/COMMON_API.yaml", "API.yaml", *MIGRATION_SOURCES, "ML_EVALUATION.md")


def doctor() -> dict:
    ensure_ignored_config()
    config = read_local_config(ROOT / ".env.local")
    versions = runtime_versions()
    runtime = runtime_database(config)
    key = "MIGRATION_DATABASE_URL"
    migration = inspect_database(database_login(config, key), key)
    if runtime["role"] == migration["role"]:
        raise PrerequisiteError("Configure separate database logins for runtime and migrations.")

    version = runtime["version"]
    versions["postgresql_server"] = f"{version // 10000}.{version % 10000}"
    report = {
        "versions": versions,
        "configuration": ".env.local exists, is ignored and untracked",
        "database": f"{LOOPBACK}:{DATABASE_PORT}/{DATABASE}",
        "database_probe": "read-only connections verified using separate runtime and migration logins",
    }
    print(json.dumps(report, indent=2), flush=True)
    return report


def smoke() -> None:
    config = read_local_config(ROOT / ".env.local")
    runtime_database(config)
    print(f"S00 smoke passed a read-only runtime query on {LOOPBACK}:{DATABASE_PORT}/{DATABASE}.", flush=True)


def run(command: list[str]) -> int:
    try:
        return subprocess.run(command, cwd=ROOT, check=False).returncode
    except OSError:
        raise PrerequisiteError("A required subprocess could not start.") from None


def npm(action: str) -> int:
    npm_path = executable("npm.cmd" if os.name == "nt" else "npm")
    args = ["test"] if action == "test" else ["run", action]
    return run([npm_path, *args])


def test() -> int:
    code = run([sys.executable, "-m", "unittest", "discover", "-s", "backend/tests", "-v"])
    return code or npm("test")


def verify() -> int:
    print("Running native runtime, tenant security, validation, development, registry, inference, review, monitoring and recovery checks.",
          flush=True)
    runtime_report = doctor()
    stages = [
        ("python -m scripts.project doctor", 0),
        ("python -m scripts.project test", test()),
        ("npm run build", npm("build")),
        ("python -m scripts.project smoke", run([sys.executable, "-m", "scripts.project", "smoke"])),
        ("python -m scripts.project db-test", run([sys.executable, "-m", "scripts.project", "db-test"])),
        ("python -m scripts.project experiment-test", run([sys.executable, "-m", "scripts.project", "experiment-test"])),
    ]
    registry = [sys.executable, "-m", "scripts.project", "registry-test"]
    if stages[2][1] == 0:
        registry.append("--browser")
    stages.append(("python -m scripts.project " + " ".join(registry[3:]), run(registry)))
    inference = [sys.executable, "-m", "scripts.project", "inference-test"]
    if stages[2][1] == 0:
        inference.append("--browser")
    stages.append(("python -m scripts.project " + " ".join(inference[3:]), run(inference)))
    review = [sys.executable, "-m", "scripts.project", "review-test"]
    if stages[2][1] == 0:
        review.append("--browser")
    stages.append(("python -m scripts.project " + " ".join(review[3:]), run(review)))
    monitoring = [sys.executable, "-m", "scripts.project", "monitoring-test"]
    if stages[2][1] == 0:
        monitoring.append("--browser")
    stages.append(("python -m scripts.project " + " ".join(monitoring[3:]), run(monitoring)))
    if stages[2][1] == 0:
        stages.append(("python -m scripts.project validation-test",
                       run([sys.executable, "-m", "scripts.project", "validation-test"])))
        stages.append(("python -m scripts.project recovery-test",
                       run([sys.executable, "-m", "scripts.project", "recovery-test"])))
    commit = capture([executable("git"), "rev-parse", "HEAD"], "Could not identify the Git checkpoint.")
    timestamp = datetime.now(timezone.utc)
    manifest = {
        "scope": "Native runtime, authorization, S04 browser validation, S06 experiments, S07 registry, S08 inference, "
                 "S09 review, S10 monitoring and S11 native recovery",
        "recorded_at": timestamp.isoformat(),
        "base_commit": commit,
        "platform": {"os": platform.system(), "architecture": platform.machine(), "logical_cpus": os.cpu_count()},
        "runtime": runtime_report,
        "contract_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in CONTRACTS},
        "validation_source_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in ("backend/app/api.py", "backend/app/worker.py", "backend/app/parse_job.py",
                         "frontend/src/live-workbench.tsx",
                         "backend/tests/validation_integration.py", "frontend/tests/validation.integration.mjs")
        },
        "development_source_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in ("backend/app/experiment_config.py", "backend/app/experiment_store.py",
                         "backend/app/experiment_artifacts.py", "backend/app/experiment_inputs.py",
                         "backend/app/development_worker.py", "backend/app/development_job.py",
                         "backend/app/development_fit.py", "backend/tests/experiment_integration.py")
        },
        "registry_source_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in ("backend/app/registry_config.py", "backend/app/registry_store.py",
                         "backend/app/registry_worker.py", "backend/app/registry_scoring.py",
                         "backend/tests/registry_integration.py", "frontend/src/model-registry.tsx",
                         "frontend/tests/registry.integration.mjs")
        },
        "inference_source_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in ("backend/app/inference_store.py", "backend/app/inference_worker.py",
                         "backend/app/inference_scoring.py", "backend/tests/inference_integration.py",
                         "frontend/src/inference.tsx", "frontend/tests/inference.integration.mjs")
        },
        "review_source_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in ("backend/app/review_store.py", "backend/tests/review_integration.py",
                         "frontend/src/prediction-review.tsx", "frontend/tests/review.integration.mjs")
        },
        "monitoring_source_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in ("backend/app/monitoring_store.py", "backend/app/monitoring_worker.py",
                         "backend/app/monitoring_statistics.py", "backend/tests/monitoring_integration.py",
                         "frontend/src/monitoring.tsx", "frontend/tests/monitoring.integration.mjs")
        },
        "recovery_source_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in ("backend/app/api.py", "backend/app/archives.py", "backend/app/development_worker.py",
                         "backend/app/inference_store.py", "backend/app/migrate.py", "backend/app/signals.py",
                         "backend/app/store.py", "backend/app/supervisor.py", "backend/app/validation_store.py",
                         "backend/tests/recovery_integration.py", "backend/tests/test_supervisor.py",
                         "frontend/src/development-experiments.tsx", "frontend/src/inference.tsx", "frontend/src/live-workbench.tsx",
                         "frontend/src/workbench.tsx", "frontend/src/workbench.css",
                         "frontend/tests/recovery.integration.mjs", "scripts/project.py", "scripts/runtime.py")
        },
        "checks": [{"command": command, "exit_code": code} for command, code in stages],
        "artifacts": ["dist/index.html", "dist/health.mjs"] if stages[2][1] == 0 else [],
        "deferred": ["verified reference import", "official-data release evidence",
                     "separate-database restore on the configured native service"],
    }
    target = ROOT / "logs" / f"verify-{timestamp:%Y%m%dT%H%M%S.%fZ}.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Verification record written to {target.relative_to(ROOT)}.")
    return next((code for _, code in stages if code != 0), 0)


def launch_application(command: str) -> int:
    module = APPLICATION_MODULES[command]
    if not ROOT.joinpath(*module.split(".")).with_suffix(".py").is_file():
        raise PrerequisiteError(f"{command} requires {module}, which has not been implemented yet.")
    return run([sys.executable, "-m", module])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("doctor", "test", "smoke", "verify", "db-test", "validation-test",
                                            "experiment-test", "registry-test", "inference-test", "review-test", "monitoring-test",
                                            "recovery-test", *APPLICATION_MODULES))
    parser.add_argument("--browser", action="store_true", help="Also exercise the built workbench in Chromium.")
    parser.add_argument("--separate-database", action="store_true",
                        help="Restore into a preprovisioned empty sentinel_s11_restore on the native service.")
    args = parser.parse_args()
    command = args.command
    if args.separate_database and command != "recovery-test":
        parser.error("--separate-database requires recovery-test")
    if args.browser and command not in ("registry-test", "inference-test", "review-test", "monitoring-test"):
        parser.error("--browser requires registry-test, inference-test, review-test or monitoring-test")
    if sys.prefix == sys.base_prefix:
        relative = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        interpreter = ROOT / ".venv" / relative
        if interpreter.is_file():
            return run([str(interpreter), "-m", "scripts.project", *sys.argv[1:]])
    try:
        if command == "doctor":
            doctor()
        elif command == "smoke":
            smoke()
        elif command == "test":
            return test()
        elif command == "verify":
            return verify()
        elif command == "db-test":
            from backend.tests.database_integration import main as verify_database
            verify_database()
        elif command == "validation-test":
            if not all(importlib.util.find_spec(module) for module in ("fastapi", "psycopg", "uvicorn")):
                raise PrerequisiteError("Install backend/requirements.txt for the S04 integration check.")
            return run([sys.executable, "-m", "backend.tests.validation_integration"])
        elif command == "review-test":
            if not all(importlib.util.find_spec(module) for module in ("fastapi", "psycopg", "uvicorn", "argon2")):
                raise PrerequisiteError("Install backend/requirements.txt for the S09 integration check.")
            return run([sys.executable, "-m", "backend.tests.review_integration",
                        *(["--browser"] if args.browser else [])])
        elif command in ("experiment-test", "registry-test", "inference-test", "monitoring-test", "recovery-test"):
            if not all(importlib.util.find_spec(mod) for mod in ("pyarrow", "sklearn", "threadpoolctl")):
                raise PrerequisiteError("Install backend/requirements.txt for model-workflow integration checks.")
            module = command.replace("-test", "_integration")
            flags = ["--browser"] if args.browser else []
            if args.separate_database:
                flags.append("--separate-database")
            return run([sys.executable, "-m", f"backend.tests.{module}", *flags])
        else:
            return launch_application(command)
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
        return 1
    except OSError:
        print("Could not read a required project file or write the local verification record.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
