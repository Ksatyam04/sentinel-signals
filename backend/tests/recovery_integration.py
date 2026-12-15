"""Exercise a process crash and a database-plus-artifact restore on native PostgreSQL."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import file_digest
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
from shutil import copyfile
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.error import URLError
from urllib.request import Request
from uuid import UUID, uuid4

from backend.app.api import build_app, ready
from backend.app.database import configured_logins, literal, sql
from backend.app.development_worker import DevelopmentLease, publish
from backend.app.migrate import migrate, schema_path
from backend.app.seed import seed_workspace
from backend.app.serve import local_server
from backend.app.store import API_ORIGIN, Store
from backend.app.validation_store import MIB, stage_archive, submit_archive
from backend.app.worker import LEASE_SECONDS, scope, work
from backend.tests.database_integration import verify_catalog
from backend.tests.experiment_integration import Client, assert_job, fixture
from backend.tests.validation_integration import require, seed, wait_for
from scripts.runtime import ROOT, PrerequisiteError, database_environment, database_login, executable, read_local_config


def digest(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


@contextmanager
def process(kind, store, port=8103):
    with subprocess.Popen(
        [sys.executable, "-B", "-m", "backend.tests.recovery_integration", kind, store.schema, str(store.artifacts),
         str(port)],
        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)


@contextmanager
def api_process(store, port=8103):
    try:
        with socket.socket() as probe:
            if sys.platform == "win32":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))
    except OSError:
        raise PrerequisiteError(f"Port {port} must be available for the isolated S11 API.") from None
    origin = f"http://127.0.0.1:{port}"
    with process("api", store, port) as child:
        def ready_http():
            require(child.poll() is None, "The isolated API process stopped during startup.")
            try:
                return Client(origin).call("/health/ready", 200)
            except URLError:
                return False

        wait_for(ready_http, f"The isolated API did not start on port {port}.", 45)
        yield origin


def backup_tool(name, login, *arguments):
    program = Path(executable("psql")).with_name(f"{name}.exe" if sys.platform == "win32" else name)
    try:
        result = subprocess.run(
            [str(program), "--no-password", *arguments], cwd=ROOT, capture_output=True,
            env=database_environment(login, "-c statement_timeout=15000 -c lock_timeout=5000"),
            timeout=90, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise PrerequisiteError(f"{name} could not run for the isolated recovery drill.") from None
    require(result.returncode == 0, f"{name} failed in the isolated recovery drill (exit {result.returncode}).")


def forced_tables(login, schema):
    return sql(login, f"""
        SELECT quote_ident(c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = {literal(schema)} AND c.relforcerowsecurity ORDER BY c.relname;
    """, "recovery schema catalog", read_only=True).splitlines()


def set_force(login, schema, tables, mode):
    statements = "\n".join(f'ALTER TABLE "{schema}".{table} {mode} ROW LEVEL SECURITY;' for table in tables)
    sql(login, f"BEGIN;\n{statements}\nCOMMIT;", "isolated recovery FORCE RLS setup")


def backup_restore(migration, store, folder, parked, tenants):
    # The API and worker are stopped. The ordinary migration owner can dump this
    # throwaway schema after suspending FORCE for its owner; runtime RLS stays enabled.
    tables = forced_tables(migration, store.schema)
    require(len(tables) == 25, "The isolated schema does not have the expected forced RLS tables.")
    dump = folder / "sentinel.dump"
    set_force(migration, store.schema, tables, "NO FORCE")
    try:
        backup_tool("pg_dump", migration, "--format=custom", "--strict-names",
                    f"--schema={store.schema}", f"--file={dump}")
    finally:
        set_force(migration, store.schema, tables, "FORCE")

    manifest = artifact_manifest(store, tenants)
    backup = folder / "backup-files"
    restored = Store(store.login, store.schema, folder / "restored-files")
    for key, sha256 in manifest.items():
        for root, source in ((backup, store.artifacts), (restored.artifacts, backup)):
            target = root / key
            target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(source / key, target)
            require(digest(target) == sha256, "An artifact copy did not match its stored SHA-256.")

    # Restore into an empty namespace with the same name so SECURITY DEFINER paths
    # and foreign keys resolve without editing the dump. The parked schema holds the source.
    sql(migration, f'ALTER SCHEMA "{store.schema}" RENAME TO "{parked}";', "park disposable recovery source")
    backup_tool("pg_restore", migration, "--dbname=sentinel_dev", "--no-owner", "--single-transaction", str(dump))
    set_force(migration, store.schema, tables, "FORCE")
    require(forced_tables(migration, store.schema) == tables, "The restored forced RLS catalog differs from the source.")
    verify_catalog(store.login, store.schema)
    require(artifact_manifest(restored, tenants) == manifest, "Restored file catalog did not match the backup.")
    return restored, {"database_dump_sha256": digest(dump), "verified_artifacts": len(manifest),
                      "artifact_sha256": sorted(manifest.values()),
                      "forced_rls_tables": len(tables)}


def artifact_manifest(store, tenants):
    manifest = {}
    with store.transaction() as conn:
        for tenant in tenants:
            scope(conn, tenant)
            for row in conn.execute("SELECT id, storage_key, sha256 FROM stored_files WHERE tenant_id = %s", (tenant,)):
                name = Path(row["storage_key"]).name
                suffix = Path(name).suffix
                key = f"{tenant}/{row['id']}{suffix}"
                require(suffix in (".zip", ".parquet", ".json") and row["storage_key"] == key,
                        "The recovery fixture has an unexpected artifact key.")
                require(digest(store.artifacts / key) == row["sha256"],
                        "A stored artifact did not match its recorded SHA-256.")
                manifest[key] = row["sha256"]
    return manifest


def next_event(client, base, cursor):
    request = Request(f"{client.url}{base}/events", headers={"Last-Event-ID": str(cursor)})
    deadline = monotonic() + 10
    with client.opener.open(request, timeout=10) as response:
        require(response.headers.get_content_type() == "text/event-stream", "Expected a restored tenant event stream.")
        fields = {}
        for line in response:
            if monotonic() >= deadline:
                break
            line = line.decode("utf-8").rstrip("\r\n")
            name, separator, value = line.partition(":")
            if name in ("id", "event", "data") and separator:
                fields[name] = value.lstrip()
            if not line and fields:
                require(fields.keys() == {"id", "event", "data"}, "The resumed event is missing fields.")
                return int(fields["id"]), fields["event"], json.loads(fields["data"])
    raise PrerequisiteError("The resumed tenant event stream did not return an event within 10 seconds.")


def run_replay_failure(store, editor, base, body, cancel):
    receipt = editor.call(f"{base}/inference-batches", 202, key=f"s11-replay-{'stop' if cancel else 'crash'}",
                          payload=body)
    path = f"{base}/predictions?batch_id={receipt['resource_id']}"
    tenant = UUID(base.rsplit("/", 1)[1])
    job_id = UUID(receipt["job_id"])
    started = monotonic()
    with process("worker-once", store) as child:
        wait_for(lambda: len(editor.call(path, 200)["items"]) == 1, "No first replay prediction was committed.")
        first = editor.call(path, 200)["items"][0]
        if cancel:
            editor.call(f"{base}/jobs/{job_id}/cancel", 200, key="s11-running-cancel",
                        payload={"reason": "Stop this synthetic replay after one committed prediction."})
            require(child.wait(timeout=15) == 0, "The worker failed after cooperative cancellation.")
        else:
            child.kill()
            require(child.wait(timeout=10) != 0, "The killed worker exited as if its job finished.")
    if cancel:
        job = assert_job(editor, base, receipt, "cancelled")
        require(job["completed_items"] == 1 and editor.call(path, 200)["items"] == [first],
                "Cancellation changed the persisted prefix or published extra predictions.")
        return receipt, {"preserved_predictions": len(editor.call(path, 200)["items"])}

    require(assert_job(editor, base, receipt, "running")["completed_items"] == 1,
            "The crashed worker did not leave its previously committed prefix.")
    with store.transaction() as conn:
        scope(conn, tenant)
        row = conn.execute("SELECT lease_token, requested_by FROM job_runs WHERE tenant_id = %s AND id = %s",
                           (tenant, job_id)).fetchone()
    stale = DevelopmentLease(tenant, job_id, row["lease_token"], UUID(body["dataset_id"]),
                             UUID(receipt["resource_id"]), row["requested_by"], "inference_batch")
    def replacement_has_lease():
        with store.transaction() as conn:
            scope(conn, tenant)
            return conn.execute("""
                SELECT 1 FROM job_runs WHERE tenant_id = %s AND id = %s AND status = 'running'
                  AND lease_token <> %s AND lease_expires_at > clock_timestamp()
            """, (tenant, job_id, stale.token)).fetchone()

    # Wait for real DB-clock expiry and check fencing while another worker owns the job.
    with process("worker", store):
        wait_for(replacement_has_lease, "No active replacement lease was observed.", LEASE_SECONDS + 15)
        require(not publish(store, stale, error="TEST_STALE_LEASE"), "A stale worker could replace the live lease.")
        assert_job(editor, base, receipt, "running")
        wait_for(lambda: editor.call(f"{base}/jobs/{job_id}", 200)["status"] == "succeeded",
                 "The restarted worker did not finish the expired replay.", 50)
    predictions = editor.call(path, 200)["items"]
    require(predictions[0] == first and [row["ordinal"] for row in predictions] == [1, 2, 3, 4]
            and len({row["cycle_id"] for row in predictions}) == 4,
            "Recovery overwrote the committed prefix, duplicated cycles, or left gaps.")
    with store.transaction() as conn:
        scope(conn, tenant)
        attempts = [row["outcome"] for row in conn.execute(
            "SELECT outcome FROM job_attempts WHERE tenant_id = %s AND job_id = %s ORDER BY attempt_no",
            (tenant, job_id))]
    require(attempts == ["lease_expired", "succeeded"], "The persisted job attempts did not record recovery.")
    return receipt, {"attempts": attempts, "predictions": len(predictions),
                     "stale_completion_rejected_during_replacement_lease": True,
                     "elapsed_seconds": round(monotonic() - started, 2)}


def check_orphan(store, tenant, asset, profile, source):
    with source.open("rb") as archive:
        staged = stage_archive(store, tenant, archive, 16 * MIB)
    with store.transaction() as conn:
        scope(conn, tenant)
        actor = conn.execute("SELECT created_by FROM sentinel_assets WHERE tenant_id = %s AND id = %s",
                             (tenant, UUID(asset))).fetchone()["created_by"]
        receipt, created = submit_archive(conn, tenant, actor, "s11-orphan-transaction", {
            "asset_id": asset, "profile_id": profile, "name": "Interrupted synthetic upload",
            "format": "uci447_zip",
        }, staged)
        require(created, "The isolated orphan fixture did not stage a new submission.")
        conn.rollback()
    with store.transaction() as conn:
        scope(conn, tenant)
        require(not conn.execute("SELECT 1 FROM stored_files WHERE tenant_id = %s AND id = %s",
                                 (tenant, staged.id)).fetchone()
                and not conn.execute("SELECT 1 FROM job_runs WHERE tenant_id = %s AND id = %s",
                                     (tenant, UUID(receipt["job_id"]))).fetchone(),
                "A rolled back submission left a published pointer or job.")
    require(digest(staged.path) == staged.digest, "The finalized orphan bytes could not be reconciled.")
    return staged.path.relative_to(store.artifacts)


def verify_signals(store, tenant, viewer, outsider, base, other, saved):
    cycles = viewer.call(f"{base}/datasets/{saved['dataset']}/cycles", 200)["items"]
    cycle = next(row for row in cycles if row["source_cycle_key"] == "fixture-cycle-1")["id"]
    route = f"cycles/{cycle}/signals"
    outsider.call(f"{base}/{route}", 403)
    outsider.call(f"/api/v1/tenants/{other}/{route}", 404)
    viewer.call(f"{base}/{route}?max_points=6001", 422)
    native = viewer.call(f"{base}/{route}?max_points=6000", 200)
    pressure = next(row for row in native["series"] if row["sensor_id"] == "PS1")
    require(native["duration_seconds"] == 60 and pressure["unit"] == "bar" and pressure["sample_rate_hz"] == 100
            and not pressure["downsampled_for_display"] and pressure["sample_count"] == 6000,
            "The native signal changed its recorded unit, time or sample count.")
    require(pressure["points"] == [{"t_seconds": index / 100, "value": 1 + index % 13 / 4} for index in range(6000)],
            "The native signal did not match the generated pressure samples.")
    preview = viewer.call(f"{base}/{route}?max_points=100", 200)
    reduced = next(row for row in preview["series"] if row["sensor_id"] == "PS1")
    require(reduced["downsampled_for_display"] and len(reduced["points"]) == 100
            and set(point["value"] for point in reduced["points"]) == {1, 4}
            and all(point == pressure["points"][round(point["t_seconds"] * 100)] for point in reduced["points"]),
            "The display view lost a bucket extremum or invented a sample.")
    matrix_cycles = viewer.call(f"{base}/datasets/{saved['training']}/cycles", 200)["items"]
    by_key = {row["source_cycle_key"]: row["id"] for row in matrix_cycles}
    a, b = (viewer.call(f"{base}/cycles/{by_key[key]}/signals?max_points=100", 200) for key in ("1", "2"))
    require(a["series"][0]["points"] != b["series"][0]["points"],
            "Selecting different matrix rows returned the same native signal.")

    with store.transaction() as conn:
        scope(conn, tenant)
        file = conn.execute("SELECT file_id FROM sentinel_datasets WHERE tenant_id = %s AND id = %s",
                            (tenant, UUID(saved["dataset"]))).fetchone()
    path = store.archive_path(tenant, file["file_id"])
    with path.open("ab") as archive:
        original_size = archive.tell()
        archive.write(b"S11 integrity fixture")
    try:
        problem = viewer.call(f"{base}/{route}?max_points=100", 409)
        require(problem["code"] == "SIGNAL_HASH_MISMATCH" and "series" not in problem,
                "The cycle read did not fail closed when the disposable archive changed.")
    finally:
        with path.open("r+b") as archive:
            archive.truncate(original_size)
    require(viewer.call(f"{base}/{route}?max_points=100", 200) == preview,
            "The restored original no longer returned the same cycle.")
    return route


def browser(data, stage):
    result = subprocess.run(
        [executable("node"), "frontend/tests/recovery.integration.mjs", stage],
        input=json.dumps(data), encoding="utf-8", capture_output=True, cwd=ROOT, timeout=220, check=False,
    )
    # The browser emits only named stages on stderr and designated receipt fields on stdout.
    if result.returncode:
        raise PrerequisiteError(result.stderr.strip() or f"Chromium failed during {stage}.")
    return json.loads(result.stdout)


def fixture_store():
    migration, runtime = configured_logins()
    schema = f"sentinel_s11_{uuid4().hex}"
    parked = f"{schema}_parked"
    sql(migration, rf"""
        BEGIN;
        CREATE SCHEMA "{schema}";
        SELECT format('GRANT USAGE ON SCHEMA %I TO %I', '{schema}', rolname)
        FROM pg_roles WHERE rolname = {literal(runtime.username)}
        \gexec
        COMMIT;
    """, "disposable S11 schema setup")
    return migration, runtime, schema, parked


def main():
    from backend.tests.inference_integration import exchange

    stamp = datetime.now(timezone.utc)
    screenshot_folder = f"logs/s11-browser-{stamp:%Y%m%dT%H%M%S.%fZ}"
    migration, runtime, schema, parked = fixture_store()
    try:
        require(migrate(migration, runtime, schema) == "created", "S11 did not migrate a clean schema.")
        require(migrate(migration, runtime, schema) == "current", "S11 migration rerun changed the schema.")
        scratch = ROOT / ".cache"
        scratch.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=scratch, prefix="s11-") as temporary:
            folder = Path(temporary)
            manager = Store(migration, schema)
            store = Store(runtime, schema, folder / "original-files")
            ids = seed(manager)
            tenant, other = (UUID(ids[key]) for key in ("tenant", "otherTenant"))
            with manager.transaction() as conn:
                hashed = conn.execute("SELECT password_hash FROM users WHERE email = 'editor@s04.example.com'").fetchone()
                seed_workspace(conn, email="owner@s11.example.com", password_hash=hashed["password_hash"],
                               name="Validation test", role="owner", tenant=tenant)
                scope(conn, tenant)
                conn.execute("UPDATE sentinel_settings SET max_expanded_mb = 16 WHERE tenant_id = %s", (tenant,))
            training = fixture(folder / "training.zip")
            test_input = exchange(folder / "completed-cycles.zip")
            base = f"/api/v1/tenants/{tenant}"
            with api_process(store):
                with process("worker", store):
                    saved = browser({**ids, "training": str(training), "testInput": str(test_input),
                                     "screenshotFolder": screenshot_folder}, "walkthrough")
                print("S11 Chromium passed upload, experiments, deployment, inference, review, monitoring and rollback.",
                      flush=True)
                body = {"asset_id": saved["asset"], "dataset_id": saved["dataset"], "model_id": saved["model"],
                        "mode": "batch", "acknowledge_external_domain": True}
                replay_body = {**body, "mode": "paced_replay", "replay_interval_ms": 5000}
                editor, outsider, viewer = (Client(API_ORIGIN) for _ in range(3))
                editor.login("editor@s04.example.com", ids["password"])
                outsider.login("owner@s04.example.com", ids["password"])
                viewer.login("viewer@s04.example.com", ids["password"])
                signal_route = verify_signals(store, tenant, viewer, outsider, base, other, saved)
                crash, recovery = run_replay_failure(store, editor, base, replay_body, cancel=False)
                cancelled, cancellation = run_replay_failure(store, editor, base, replay_body, cancel=True)
                orphan = check_orphan(store, tenant, saved["asset"], ids["profile"], training)
                requests = editor.call(f"{base}/label-requests?prediction_id={saved['prediction']}", 200)["items"]
                require(len(requests) == 1, "Expected one reviewed fixture label request.")
                paths = {
                    "experiment": f"experiments/{saved['experiment']}",
                    "model": f"models/{saved['model']}",
                    "evaluations": f"models/{saved['model']}/evaluations",
                    "deployments": f"assets/{saved['asset']}/deployments",
                    "prediction": f"predictions/{saved['prediction']}",
                    "annotations": f"label-requests/{requests[0]['id']}/annotations",
                    "monitoring": f"monitoring-runs/{saved['report']}",
                    "cycle_signals": signal_route,
                    "crash_batch": f"inference-batches/{crash['resource_id']}",
                    "cancelled_batch": f"inference-batches/{cancelled['resource_id']}",
                    "crash_job": f"jobs/{crash['job_id']}",
                    "cancelled_job": f"jobs/{cancelled['job_id']}",
                }
                before = {name: editor.call(f"{base}/{path}", 200) for name, path in paths.items()}
                with store.transaction() as conn:
                    scope(conn, tenant)
                    recent = conn.execute("""
                        SELECT id FROM tenant_events WHERE tenant_id = %s ORDER BY id DESC LIMIT 2
                    """, (tenant,)).fetchall()
                require(len(recent) == 2, "Expected two committed events to verify cursor continuity.")
                latest_cursor, resume_cursor = (row["id"] for row in recent)
                saved_event = next_event(editor, base, resume_cursor)
                require(saved_event[0] == latest_cursor, "The pre-backup event cursor did not resume.")
                outsider.call(f"{base}/models/{saved['model']}", 403)
                outsider.call(f"/api/v1/tenants/{other}/models/{saved['model']}", 404)
                outsider.call(f"/api/v1/tenants/{other}/predictions/{saved['prediction']}", 404)
                print("S11 passed real worker termination, natural lease recovery and cancellation.",
                      flush=True)

            restored, backup = backup_restore(migration, store, folder, parked, (tenant, other))
            require(not (restored.artifacts / orphan).exists(), "Unreferenced bytes entered the restore.")
            require(migrate(migration, runtime, schema) == "current", "Restored migration history differs.")
            # Reopening on the other allowed loopback origin avoids Windows TIME_WAIT on 8103.
            with api_process(restored, port=5103) as restored_origin:
                editor.url = outsider.url = viewer.url = restored_origin
                after = {name: editor.call(f"{base}/{path}", 200) for name, path in paths.items()}
                require(before == after, "Persisted responses changed after API restart and restore.")
                require(next_event(editor, base, resume_cursor) == saved_event,
                        "The restored event stream did not resume at its original cursor.")
                outsider.call(f"{base}/monitoring-runs/{saved['report']}", 403)
                replay_route = f"{base}/inference-batches"
                viewer.call(replay_route, 403, key="s11-replay-crash", payload=replay_body)
                editor.call(replay_route, 403, key="s11-replay-crash", payload=replay_body, csrf=False)
                replayed = editor.call(replay_route, 202, key="s11-replay-crash", payload=replay_body)
                require(replayed == crash, "Restoring the database lost the original submission receipt.")
                conflict = editor.call(replay_route, 409, key="s11-replay-crash", payload=body)
                require(conflict["code"] == "IDEMPOTENCY_CONFLICT", "The restored key did not reject a changed request.")
                restored_browser = browser({"password": ids["password"], "report": saved["report"], "origin": restored_origin,
                                            "screenshotFolder": screenshot_folder}, "restored")
                repeated = editor.call(f"{base}/inference-batches", 202, key="s11-restored-scoring", payload=body)
                event_id, topic, payload = next_event(editor, base, latest_cursor)
                require(event_id > latest_cursor and topic == "job.updated"
                        and payload.get("job_id") == repeated["job_id"] and payload.get("status") == "queued",
                        "The restored event sequence did not continue with the new job.")
                new_batch = editor.call(f"{replay_route}/{repeated['resource_id']}", 200)
                require(new_batch["deployment_id"] == before["crash_batch"]["deployment_id"],
                        "The restored batch did not pin the rolled-back deployment.")
                with process("worker-once", restored) as child:
                    require(child.wait(timeout=45) == 0, "The worker failed to score restored artifacts.")
                assert_job(editor, base, repeated, "succeeded")
                old_rows, new_rows = (editor.call(f"{base}/predictions?batch_id={batch}", 200)["items"]
                                      for batch in (crash["resource_id"], repeated["resource_id"]))
                require(len(old_rows) == len(new_rows) == 4 and all(
                    all(old[key] == new[key] for key in ("cycle_id", "model_id", "predicted_class", "probabilities", "explanation"))
                    for old, new in zip(old_rows, new_rows, strict=True)
                ), "Restored batch scoring did not reproduce the original predictions.")
            report = {"recorded_at": stamp.isoformat(),
                      "runtime": {"os": platform.system(), "machine": platform.machine(), "logical_cpus": os.cpu_count(),
                                  "python": platform.python_version(), "scikit_learn": version("scikit-learn")},
                      "browser": {**saved["evidence"], "restored": restored_browser},
                      "training_source_sha256": digest(training), "inference_source_sha256": digest(test_input),
                      "worker_recovery": recovery, "running_cancellation": cancellation, "backup_restore": backup,
                      "matched_responses": sorted(after), "restored_prediction_parity_count": len(new_rows),
                      "restored_replay": "original receipt, role and CSRF checks, changed payload rejected",
                      "restored_event_cursor_continued": True,
                      "restored_rollback_activation_used": True,
                      "signal_archive_hash_mismatch_rejected": True,
                      "unreferenced_archive_excluded": True}
    finally:
        sql(migration, f'DROP SCHEMA IF EXISTS "{schema}" CASCADE;\nDROP SCHEMA IF EXISTS "{parked}" CASCADE;',
            "disposable S11 schema cleanup")
    target = ROOT / "logs" / f"s11-recovery-{stamp:%Y%m%dT%H%M%S.%fZ}.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"S11 verified restored runtime authorization, browser reads and frozen serving. Receipt: {target.relative_to(ROOT)}")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 1:
            main()
        else:
            kind, schema, folder, port = sys.argv[1:]
            require(schema.startswith("sentinel_s11_"), "S11 processes require a disposable schema.")
            require(port in ("8103", "5103"), "S11 API processes require an assigned loopback port.")
            schema_path(schema)
            runtime = database_login(read_local_config(ROOT / ".env.local"), "DATABASE_URL")
            store = Store(runtime, schema, Path(folder))
            if kind in ("worker", "worker-once"):
                work(store, once=kind == "worker-once")
            elif kind == "api":
                ready(store)
                server = local_server(build_app(store))
                server.config.port = int(port)
                server.run()
            else:
                raise PrerequisiteError("Unknown S11 subprocess.")
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
