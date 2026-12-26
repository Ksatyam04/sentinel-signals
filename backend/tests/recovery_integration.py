"""Exercise a process crash and a database-plus-artifact restore on native PostgreSQL."""

from contextlib import contextmanager
from csv import DictReader
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import file_digest
from importlib.metadata import version
from io import StringIO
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
from backend.app.events import EVENT_WINDOW
from backend.app.inference_store import spreadsheet_cell
from backend.app.migrate import migrate, schema_path
from backend.app.seed import seed_workspace
from backend.app.serve import local_server
from backend.app.store import API_ORIGIN, Store, tenant_lock
from backend.app.validation_store import MIB, stage_archive, submit_archive
from backend.app.worker import LEASE_SECONDS, scope, work
from backend.tests.database_integration import verify_catalog
from backend.tests.experiment_integration import Client, assert_job, fixture
from backend.tests.validation_integration import require, seed, wait_for
from scripts.runtime import (
    DATABASE, DATABASE_PORT, RECOVERY_RESTORE_DATABASE, ROOT, DatabaseLogin, PrerequisiteError,
    database_environment, executable, inspect_database,
)

RECOVERY_RUNTIME = "SENTINEL_S11_RUNTIME_CONNECTION"


def digest(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


@contextmanager
def process(kind, store, port=8103):
    env = os.environ.copy()
    env[RECOVERY_RUNTIME] = json.dumps({
        "username": store.login.username, "password": store.login.password,
        "database": store.login.database, "port": store.login.port,
    })
    with subprocess.Popen(
        [sys.executable, "-B", "-m", "backend.tests.recovery_integration", kind, store.schema, str(store.artifacts),
         str(port)],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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


def postgres_tool(name, login, *arguments):
    program = Path(executable("psql")).with_name(f"{name}.exe" if sys.platform == "win32" else name)
    try:
        result = subprocess.run(
            [str(program), "--no-password", *arguments], cwd=ROOT, capture_output=True,
            env=database_environment(login, "-c statement_timeout=15000 -c lock_timeout=5000"),
            timeout=90, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise PrerequisiteError(f"{name} could not run for the isolated recovery drill.") from None
    return result.returncode


def forced_tables(login, schema):
    return sql(login, f"""
        SELECT quote_ident(c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = {literal(schema)} AND c.relforcerowsecurity ORDER BY c.relname;
    """, "recovery schema catalog", read_only=True).splitlines()


def force_statements(schema, tables, mode="FORCE"):
    return "\n".join(f'ALTER TABLE "{schema}".{table} {mode} ROW LEVEL SECURITY;' for table in tables)


def native_restore_logins(migration, runtime):
    require(sql(migration, f"""
        SELECT EXISTS (SELECT FROM pg_database WHERE datname = {literal(RECOVERY_RESTORE_DATABASE)});
    """, "check the dedicated restore database exists", read_only=True) == "t",
            f"Preprovisioned restore database {RECOVERY_RESTORE_DATABASE} is absent on the configured native service.")
    target_migration = replace(migration, database=RECOVERY_RESTORE_DATABASE)
    target_runtime = replace(runtime, database=RECOVERY_RESTORE_DATABASE)
    for login in (target_migration, target_runtime):
        require(inspect_database(login, "preprovisioned S11 restore database")["ordinary"],
                "The preprovisioned S11 restore database requires ordinary logins.")
    require(sql(target_migration, """
            SELECT NOT EXISTS (
                SELECT FROM pg_namespace WHERE nspname NOT IN ('public', 'information_schema')
                  AND nspname !~ '^pg_'
            ) AND NOT EXISTS (
                SELECT FROM pg_class WHERE relnamespace = 'public'::regnamespace
            ) AND has_database_privilege(current_database(), 'CREATE');
        """, "verify the dedicated restore database is empty", read_only=True) == "t",
            "The dedicated restore database must be empty and grant the existing migration role CREATE.")
    return target_migration, target_runtime


def backup_restore(migration, store, folder, parked, tenants, target_migration, target_runtime):
    separate = migration.database != target_migration.database
    # The API and worker are stopped. The ordinary migration owner can dump this
    # throwaway schema after suspending FORCE for its owner; runtime RLS stays enabled.
    tables = forced_tables(migration, store.schema)
    require(len(tables) == 25, "The isolated schema does not have the expected forced RLS tables.")
    dump = folder / "sentinel.dump"
    force = force_statements(store.schema, tables)
    sql(migration, f"BEGIN;\n{force_statements(store.schema, tables, 'NO FORCE')}\nCOMMIT;",
        "temporarily allow the disposable schema owner to dump rows")
    try:
        require(postgres_tool("pg_dump", migration, "--format=custom", "--strict-names",
                              f"--schema={store.schema}", f"--file={dump}") == 0,
                "pg_dump failed for the disposable recovery schema.")
    finally:
        sql(migration, f"BEGIN;\n{force}\nCOMMIT;", "restore FORCE RLS on the disposable source schema")

    manifest = artifact_manifest(store, tenants)
    backup = folder / "backup-files"
    restored = Store(target_runtime, store.schema, folder / "restored-files")
    for key, sha256 in manifest.items():
        for root, source in ((backup, store.artifacts), (restored.artifacts, backup)):
            target = root / key
            target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(source / key, target)
            require(digest(target) == sha256, "An artifact copy did not match its stored SHA-256.")

    # Restore into an empty namespace with the same name so SECURITY DEFINER paths
    # and foreign keys resolve without editing the dump. The parked schema holds the source.
    restore_sql = folder / "restore.sql"
    require(postgres_tool("pg_restore", migration, "--no-owner", f"--file={restore_sql}", str(dump)) == 0,
            "pg_restore could not render the disposable schema dump.")
    security_sql = folder / "restore-security.sql"
    security = f"""
        {force}
        UPDATE "{store.schema}".auth_sessions SET revoked_at = clock_timestamp()
        WHERE revoked_at IS NULL;
        DELETE FROM "{store.schema}".preauth_csrf;
    """
    restore_args = ("-X", "--quiet", "--set=ON_ERROR_STOP=1", "--single-transaction",
                    f"--file={restore_sql}", f"--file={security_sql}")
    if not separate:
        sql(migration, f'ALTER SCHEMA "{store.schema}" RENAME TO "{parked}";', "park disposable recovery source")
    # Inject an ordinary DDL failure after the dump is loaded. The target must stay empty.
    # FORCE and session invalidation must commit with the restored data.
    security_sql.write_text(security + force_statements(store.schema, ('"missing_restore_fixture"',)) + "\n",
                            encoding="utf-8")
    require(postgres_tool("psql", target_migration, *restore_args) == 3,
            "The restore with an invalid policy statement did not fail as expected.")
    require(sql(target_migration, f"SELECT to_regnamespace({literal(store.schema)}) IS NULL;",
                "check the failed restore left no schema", read_only=True) == "t",
            "A failed policy restore left a visible target schema.")
    security_sql.write_text(security, encoding="utf-8")
    require(postgres_tool("psql", target_migration, *restore_args) == 0, "The atomic schema and policy restore failed.")
    require(forced_tables(target_migration, store.schema) == tables, "The restored forced RLS catalog differs from the source.")
    verify_catalog(target_runtime, store.schema)
    require(artifact_manifest(restored, tenants) == manifest, "Restored file catalog did not match the backup.")
    return restored, {"database_dump_sha256": digest(dump), "verified_artifacts": len(manifest),
                      "artifact_sha256": sorted(manifest.values()),
                      "forced_rls_tables": len(tables), "failed_policy_restore_rolled_back": True,
                      "source_database": migration.database, "restore_database": target_migration.database,
                      "separate_database": separate}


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


def verify_expired_cursor(store, editor, base, tenant):
    with store.transaction() as conn:
        scope(conn, tenant)
        tenant_lock(conn, tenant)
        cursor = conn.execute("SELECT max(id) AS id FROM tenant_events WHERE tenant_id = %s",
                              (tenant,)).fetchone()["id"]
        require(cursor is not None, "The restore needs a persisted cursor to test expiration.")
        conn.execute("""
            INSERT INTO tenant_events(tenant_id, topic, payload)
            SELECT %s, 'fixture.cursor', '{}'::jsonb FROM generate_series(1, %s)
        """, (tenant, EVENT_WINDOW - 1))
    first, topic, _ = next_event(editor, base, cursor)
    require(first > cursor and topic == "fixture.cursor", "The oldest retained cursor could not resume.")

    with store.transaction() as conn:
        scope(conn, tenant)
        tenant_lock(conn, tenant)
        latest = conn.execute("""
            INSERT INTO tenant_events(tenant_id, topic, payload)
            VALUES (%s, 'fixture.cursor', '{}'::jsonb) RETURNING id
        """, (tenant,)).fetchone()["id"]
        require(conn.execute("SELECT 1 FROM tenant_events WHERE tenant_id = %s AND id = %s",
                             (tenant, cursor)).fetchone(), "The expired cursor was no longer persisted.")
    require(next_event(editor, base, cursor) == (latest, "resync_required", {"reason": "cursor_unavailable"}),
            "A persisted cursor outside the replay window did not resynchronize at the current head.")


def interrupt_replay(store, editor, base, body, *, cancel=False):
    receipt = editor.call(f"{base}/inference-batches", 202, key=f"s11-replay-{'stop' if cancel else 'crash'}",
                          payload=body)
    path = f"{base}/predictions?batch_id={receipt['resource_id']}"
    tenant = UUID(base.rsplit("/", 1)[1])
    job_id = UUID(receipt["job_id"])
    with process("worker-once", store) as child:
        wait_for(lambda: editor.call(path, 200)["items"], "No first replay prediction was committed.")
        rows = editor.call(path, 200)["items"]
        require(len(rows) == 1, "The replay passed its first cycle before interruption.")
        first = rows[0]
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

    job = assert_job(editor, base, receipt, "running")
    require(job["completed_items"] == 1 and editor.call(path, 200)["items"] == [first],
            "The crashed worker did not leave its previously committed prefix.")
    with store.transaction() as conn:
        scope(conn, tenant)
        row = conn.execute("""
            SELECT lease_token, requested_by, lease_expires_at, lease_expires_at > clock_timestamp() AS live
            FROM job_runs WHERE tenant_id = %s AND id = %s
        """, (tenant, job_id)).fetchone()
    require(row["live"], "The replay lease expired before the interrupted snapshot was recorded.")
    stale = DevelopmentLease(tenant, job_id, row["lease_token"], UUID(body["dataset_id"]),
                             UUID(receipt["resource_id"]), row["requested_by"], "inference_batch")
    return receipt, (job, first, stale, row["lease_expires_at"])


def job_attempts(store, tenant, job_id):
    with store.transaction() as conn:
        scope(conn, tenant)
        return [row["outcome"] for row in conn.execute("""
            SELECT outcome FROM job_attempts WHERE tenant_id = %s AND job_id = %s ORDER BY attempt_no
        """, (tenant, job_id))]


def recover_replay(store, editor, base, receipt, snapshot, queued):
    job, first, stale, expires_at = snapshot
    tenant, job_id = stale.tenant, stale.job
    path = f"{base}/predictions?batch_id={receipt['resource_id']}"
    require(assert_job(editor, base, receipt, "running") == job
            and editor.call(path, 200)["items"] == [first]
            and job_attempts(store, tenant, job_id) == [None],
            "Restore changed the interrupted replay, its prefix or its open attempt.")
    with store.transaction() as conn:
        scope(conn, tenant)
        row = conn.execute("""
            SELECT lease_token, lease_expires_at FROM job_runs WHERE tenant_id = %s AND id = %s
        """, (tenant, job_id)).fetchone()
        require(row["lease_token"] == stale.token and row["lease_expires_at"] == expires_at,
                "The stopped worker's lease did not survive restore.")

    def replacement_has_lease():
        with store.transaction() as conn:
            scope(conn, tenant)
            return conn.execute("""
                SELECT 1 FROM job_runs WHERE tenant_id = %s AND id = %s AND status = 'running'
                  AND lease_token <> %s AND lease_expires_at > clock_timestamp()
            """, (tenant, job_id, stale.token)).fetchone()

    # The queued batch and interrupted replay can be claimed in either order.
    started = monotonic()
    with process("worker", store):
        wait_for(replacement_has_lease, "No active replacement lease was observed.", LEASE_SECONDS + 15)
        require(not publish(store, stale, error="TEST_STALE_LEASE"), "A stale worker could replace the live lease.")
        require(assert_job(editor, base, receipt, "running")["completed_items"] >= job["completed_items"],
                "Replacement progress omitted the committed replay prefix.")
        wait_for(lambda: editor.call(f"{base}/jobs/{job_id}", 200)["status"] == "succeeded",
                 "The restarted worker did not finish the expired replay.", 50)
        wait_for(lambda: editor.call(f"{base}/jobs/{queued['job_id']}", 200)["status"] == "succeeded",
                 "The restored worker did not finish the queued batch.", 50)
    predictions = editor.call(path, 200)["items"]
    require(predictions[0] == first and [row["ordinal"] for row in predictions] == [1, 2, 3, 4]
            and len({row["cycle_id"] for row in predictions}) == 4,
            "Recovery overwrote the committed prefix, duplicated cycles, or left gaps.")
    attempts = job_attempts(store, tenant, job_id)
    require(attempts == ["lease_expired", "succeeded"], "The persisted job attempts did not record recovery.")
    with store.transaction() as conn:
        scope(conn, tenant)
        expired = conn.execute("""
            SELECT finished_at FROM job_attempts WHERE tenant_id = %s AND job_id = %s AND lease_token = %s
        """, (tenant, job_id, stale.token)).fetchone()
        require(expired["finished_at"] >= expires_at, "The replacement expired a still-live lease.")
    return predictions, {"attempts": attempts, "predictions": len(predictions),
                         "preserved_predictions": 1, "crossed_backup_restore": True,
                         "lease_deadline_respected": True,
                         "stale_completion_rejected_during_replacement_lease": True,
                         "replacement_elapsed_seconds": round(monotonic() - started, 2)}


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


def cancel_development_fit(store, editor, base, experiment, training):
    previous = editor.call(f"{base}/experiments/{experiment}", 200)
    tenant = UUID(base.rsplit("/", 1)[1])
    # The walkthrough consumed its split for exploratory scoring. Reproduce the same
    # development partition without moving any group between development and holdout.
    split = editor.call(f"{base}/split-protocols", 201, key="s11-cancellation-split", payload={
        "dataset_id": training, "method": "cycle_stratified", "seed": 447, "holdout_fraction": 0.2, "cv_folds": 3,
    })
    require(split["assignment_sha256"] == previous["development_report"]["lineage"]["split_sha256"],
            "The cancellation fixture did not reproduce the original partition.")
    existing_files = set((store.artifacts / str(tenant)).iterdir())
    # Give the fixture a window to cancel after a real fit step, using the existing search bounds.
    receipt = editor.call(f"{base}/experiments", 202, key="s11-cancel-running-fit", payload={
        "feature_set_id": previous["feature_set_id"], "split_protocol_id": split["id"],
        "candidates": [{"algorithm": "random_forest", "n_estimators": 128, "max_depth": depth}
                       for depth in range(4, 9)],
        "resource_budget": {"cpu_threads": 2, "max_seconds": 90, "max_candidates": 5},
    })
    started = monotonic()
    with process("worker-once", store) as child:
        wait_for(lambda: next(store.artifacts.glob("job-*/step-1"), None),
                 "No completed fit step was observed before cancellation.")
        job = assert_job(editor, base, receipt, "running")
        require(job["stage"] == "Fitting development candidates", "The fitting job was not in its native fit stage.")
        editor.call(f"{base}/jobs/{receipt['job_id']}/cancel", 200, key="s11-stop-running-fit",
                    payload={"reason": "Cancel after observing a generated development fit step."})
        require(child.wait(timeout=15) == 0, "The worker did not exit cleanly after fitting cancellation.")
    assert_job(editor, base, receipt, "cancelled")
    result = editor.call(f"{base}/experiments/{receipt['resource_id']}", 200)
    require(result["candidate_model_ids"] == [] and result["development_report"] is None,
            "A cancelled fit published models or a development report.")
    require(set((store.artifacts / str(tenant)).iterdir()) == existing_files
            and not list(store.artifacts.glob("job-*")), "A cancelled fit left staged model files or scratch state.")
    with store.transaction() as conn:
        scope(conn, tenant)
        exposure = conn.execute("""
            SELECT exposure_kind, count(*) AS groups FROM sentinel_evaluation_exposures
            WHERE tenant_id = %s AND job_id = %s GROUP BY exposure_kind
        """, (tenant, UUID(receipt["job_id"]))).fetchall()
    require(exposure == [{"exposure_kind": "development", "groups": 15}],
            "Fitting cancellation changed development exposure or opened the holdout.")
    return receipt, {"real_fit_step_observed": True, "published_candidates": len(result["candidate_model_ids"]),
                     "retained_development_groups": exposure[0]["groups"],
                     "elapsed_seconds": round(monotonic() - started, 2)}


def verify_download(viewer, base, file_id, expected):
    with viewer.opener.open(Request(f"{viewer.url}{base}/files/{file_id}"), timeout=20) as response:
        require(response.status == 200 and response.read() == expected
                and response.headers.get_content_type() == "application/octet-stream"
                and response.headers.get("Cache-Control") == "no-store"
                and response.headers.get("Content-Disposition") == f'attachment; filename="{file_id}.zip"',
                "The authenticated download changed its bytes or private attachment headers.")


def verify_export(viewer, outsider, base, other, saved):
    batch = saved["batch"]
    suffix = f"/inference-batches/{batch}/predictions.csv"
    Client(viewer.url).call(base + suffix, 401)
    outsider.call(base + suffix, 403)
    outsider.call(f"/api/v1/tenants/{other}{suffix}", 404)
    with viewer.opener.open(Request(viewer.url + base + suffix), timeout=20) as response:
        require(response.status == 200 and response.headers.get_content_type() == "text/csv"
                and response.headers.get("Cache-Control") == "no-store"
                and response.headers.get("Content-Disposition") == f'attachment; filename="predictions-{batch}.csv"',
                "The prediction export did not use private CSV attachment headers.")
        content = response.read()
    rows = list(DictReader(StringIO(content.decode("utf-8"), newline="")))
    predictions = viewer.call(f"{base}/predictions?batch_id={batch}", 200)["items"]
    dataset = viewer.call(f"{base}/datasets/{saved['dataset']}", 200)
    model = viewer.call(f"{base}/models/{predictions[0]['model_id']}", 200)
    require(len(rows) == len(predictions) == 4 and all(
        row["prediction_id"] == prediction["id"] and row["model_id"] == prediction["model_id"]
        and row["source_cycle_key"] == prediction["source_cycle_key"]
        and row["training_split_sha256"] == model["training_split_sha256"]
        and row["model_artifact_sha256"] == model["artifact_sha256"] and row["evaluation_scope"] == "exploratory"
        and row["dataset_sha256"] == dataset["source_sha256"] and row["scope_warning"] == prediction["scope_warning"]
        and int(row["predicted_class"]) == prediction["predicted_class"]
        and [float(row[f"probability_{index}"]) for index in range(3)] == prediction["probabilities"]
        and row["published_at_utc"].endswith("+00:00")
        and row["accepted_label"] == ("2" if prediction["id"] == saved["prediction"] else "")
        for row, prediction in zip(rows, predictions, strict=True)
    ), "The export lost saved prediction order, artifact lineage, scope or accepted labels.")
    for value in ("=fixture", " +fixture", "-fixture", "@fixture", "\tfixture", "\rfixture", "\nfixture"):
        require(spreadsheet_cell(value) == "'" + value, "Spreadsheet formula neutralization failed.")
    require(spreadsheet_cell(-1) == -1, "Spreadsheet protection altered a numeric field.")
    return content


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
        training_file = conn.execute("SELECT file_id FROM sentinel_datasets WHERE tenant_id = %s AND id = %s",
                                     (tenant, UUID(saved["training"]))).fetchone()
    path = store.archive_path(tenant, file["file_id"])
    download = f"files/{file['file_id']}"
    expected_archive = path.read_bytes()
    verify_download(viewer, base, file["file_id"], expected_archive)
    Client(viewer.url).call(f"{base}/{download}", 401)
    outsider.call(f"{base}/{download}", 403)
    outsider.call(f"/api/v1/tenants/{other}/{download}", 404)
    viewer.call(f"{base}/files/{uuid4()}", 404)
    with path.open("ab") as archive:
        original_size = archive.tell()
        archive.write(b"S11 integrity fixture")
    try:
        download_error = viewer.call(f"{base}/{download}", 409)
        require(download_error["code"] == "ARTIFACT_HASH_MISMATCH",
                "The download did not refuse bytes that differed from the stored digest.")
        problem = viewer.call(f"{base}/{route}?max_points=100", 409)
        require(problem["code"] == "SIGNAL_HASH_MISMATCH" and "series" not in problem,
                "The cycle read did not fail closed when the disposable archive changed.")
    finally:
        with path.open("r+b") as archive:
            archive.truncate(original_size)
    require(viewer.call(f"{base}/{route}?max_points=100", 200) == preview,
            "The restored original no longer returned the same cycle.")
    return route, file["file_id"], expected_archive, training_file["file_id"]


def verify_labeled_archive_hidden(viewer, base, dataset_id, file_id):
    require(viewer.call(f"{base}/datasets/{dataset_id}", 200)["archive_file_id"] is None,
            "A labeled training archive advertised an unaudited download.")
    viewer.call(f"{base}/files/{file_id}", 404)


def verify_private_split_manifest(store, tenant, base, split_id, clients):
    with store.transaction() as conn:
        scope(conn, tenant)
        record = conn.execute("""
            SELECT assignments_file_id, assignment_sha256
            FROM sentinel_split_protocols WHERE tenant_id = %s AND id = %s
        """, (tenant, UUID(split_id))).fetchone()
    require(digest(store.artifacts / str(tenant) / f"{record['assignments_file_id']}.json")
            == record["assignment_sha256"], "The private assignment fixture is missing or incorrect.")
    for client in clients:
        denied = client.call(f"{base}/files/{record['assignments_file_id']}", 404)
        require(denied["code"] == "RESOURCE_NOT_FOUND", "Private manifests must use the opaque file denial.")


def verify_private_model_inputs(store, tenant, base, experiment_id, clients):
    with store.transaction() as conn:
        scope(conn, tenant)
        experiment = UUID(experiment_id)
        models = conn.execute("""
            SELECT artifact_file_id FROM sentinel_models WHERE tenant_id = %s AND experiment_id = %s
        """, (tenant, experiment)).fetchall()
        features = conn.execute("""
            SELECT f.artifact_file_id FROM sentinel_experiments e
            JOIN sentinel_feature_sets f ON (f.tenant_id, f.id) = (e.tenant_id, e.feature_set_id)
            WHERE e.tenant_id = %s AND e.id = %s
        """, (tenant, experiment)).fetchone()
    require(len(models) == 3 and features and features["artifact_file_id"],
            "Expected the trained candidate bundles and feature file from the browser experiment.")
    for artifact in [*models, features]:
        for client in clients:
            denied = client.call(f"{base}/files/{artifact['artifact_file_id']}", 404)
            require(denied["code"] == "RESOURCE_NOT_FOUND", "Private model inputs and outputs must use the opaque file denial.")


def verify_restored_holdout(store, tenant, owner, editor, viewer, base, saved):
    # A fresh split record is sealed, but its underlying cycles still carry exposure.
    resealed = editor.call(f"{base}/split-protocols", 201, key="s11-restored-new-split", payload={
        "dataset_id": saved["training"], "method": "cycle_stratified", "seed": 62011,
        "holdout_fraction": 0.2, "cv_folds": 3,
    })
    require(resealed["holdout_state"] == "sealed"
            and resealed["assignment_sha256"] != saved["evidence"]["split_sha256"],
            "Expected a new split with a different assignment digest.")
    verify_private_split_manifest(store, tenant, base, resealed["id"], (owner, editor, viewer))
    rejection = owner.call(f"{base}/models/{saved['model']}/evaluations", 409,
                           key="s11-restored-confirmatory", payload={
        "split_protocol_id": resealed["id"], "scope": "confirmatory", "limitations": "",
        "external_exposure": {"status": "none_declared", "notes": ""},
    })
    require(rejection["code"] == "HOLDOUT_ALREADY_EXPOSED",
            "Restoring and reseeding allowed previously exposed cycles to pass the exposure gate.")
    return {"new_assignment_sha256": resealed["assignment_sha256"], "confirmatory_denial": rejection["code"]}


def browser(data, stage):
    result = subprocess.run(
        [executable("node"), "frontend/tests/recovery.integration.mjs", stage],
        input=json.dumps(data), encoding="utf-8", capture_output=True, cwd=ROOT, timeout=220, check=False,
    )
    # The browser emits only named stages on stderr and designated receipt fields on stdout.
    if result.returncode:
        raise PrerequisiteError(result.stderr.strip() or f"Chromium failed during {stage}.")
    return json.loads(result.stdout)


def fixture_schema(migration, runtime):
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
    return schema, parked


def run_drill(migration, runtime, target_migration, target_runtime):
    from backend.tests.inference_integration import exchange

    stamp = datetime.now(timezone.utc)
    screenshot_folder = f"logs/s11-browser-{stamp:%Y%m%dT%H%M%S.%fZ}"
    schema, parked = fixture_schema(migration, runtime)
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
                editor, outsider, viewer, owner = (Client(API_ORIGIN) for _ in range(4))
                identities = (
                    (editor, "editor@s04.example.com"),
                    (outsider, "owner@s04.example.com"),
                    (viewer, "viewer@s04.example.com"),
                    (owner, "owner@s11.example.com"),
                )
                for client, email in identities:
                    client.login(email, ids["password"])
                signal_route, archive_id, archive_bytes, training_file_id = verify_signals(
                    store, tenant, viewer, outsider, base, other, saved,
                )
                verify_labeled_archive_hidden(viewer, base, saved["training"], training_file_id)
                export_bytes = verify_export(viewer, outsider, base, other, saved)
                cancelled, cancellation = interrupt_replay(store, editor, base, replay_body, cancel=True)
                fit, fitting_cancellation = cancel_development_fit(
                    store, editor, base, saved["experiment"], saved["training"],
                )
                orphan = check_orphan(store, tenant, saved["asset"], ids["profile"], training)
                requests = editor.call(f"{base}/label-requests?prediction_id={saved['prediction']}", 200)["items"]
                require(len(requests) == 1, "Expected one reviewed fixture label request.")
                paths = {
                    "experiment": f"experiments/{saved['experiment']}",
                    "splits": f"split-protocols?dataset_id={saved['training']}",
                    "model": f"models/{saved['model']}",
                    "evaluations": f"models/{saved['model']}/evaluations",
                    "deployments": f"assets/{saved['asset']}/deployments",
                    "prediction": f"predictions/{saved['prediction']}",
                    "annotations": f"label-requests/{requests[0]['id']}/annotations",
                    "monitoring": f"monitoring-runs/{saved['report']}",
                    "cycle_signals": signal_route,
                    "cancelled_batch": f"inference-batches/{cancelled['resource_id']}",
                    "cancelled_job": f"jobs/{cancelled['job_id']}",
                    "cancelled_fit": f"experiments/{fit['resource_id']}",
                    "cancelled_fit_job": f"jobs/{fit['job_id']}",
                }
                before = {name: editor.call(f"{base}/{path}", 200) for name, path in paths.items()}
                split_id = before["experiment"]["split_protocol_id"]
                require(any(split["id"] == split_id and split["holdout_state"] == "consumed"
                            for split in before["splits"]["items"]),
                        "The exploratory evaluation did not consume its holdout.")
                verify_private_split_manifest(store, tenant, base, split_id, (owner, editor, viewer))
                verify_private_model_inputs(store, tenant, base, saved["experiment"], (owner, editor, viewer))
                inspection_route = f"{base}/split-protocols/{split_id}/holdout/inspect"
                inspection_args = {"key": "s11-inspection", "payload": {"reason": "Verify generated holdout audit."}}
                inspection = owner.call(inspection_route, 200, **inspection_args)
                require(inspection["split_protocol_id"] == split_id and inspection["holdout_state"] == "consumed"
                        and len(inspection["labels"]) == 3,
                        "Owner inspection did not return the consumed fixture holdout.")
                replay_route = f"{base}/inference-batches"
                baseline = editor.call(replay_route, 202, key="s11-rollback-baseline", payload=body)
                with process("worker-once", store) as child:
                    require(child.wait(timeout=45) == 0, "The source worker failed to score the rollback baseline.")
                assert_job(editor, base, baseline, "succeeded")
                source_rows = editor.call(f"{base}/predictions?batch_id={baseline['resource_id']}", 200)["items"]
                require(len(source_rows) == 4, "The rollback baseline did not score every fixture cycle.")
                crash, crash_snapshot = interrupt_replay(store, editor, base, replay_body)
                for name, path in (("crash_batch", f"inference-batches/{crash['resource_id']}"),
                                   ("crash_job", f"jobs/{crash['job_id']}")):
                    paths[name] = path
                    before[name] = editor.call(f"{base}/{path}", 200)
                # All source workers have stopped. Leave this real submission in the snapshot.
                queued_key = "s11-queued-before-backup"
                queued = editor.call(replay_route, 202, key=queued_key, payload=body)
                queued_job = assert_job(editor, base, queued, "queued")
                queued_predictions = f"{base}/predictions?batch_id={queued['resource_id']}"
                require(queued_job["completed_items"] == 0 and not editor.call(queued_predictions, 200)["items"],
                        "The pre-backup batch already had published work.")
                with store.transaction() as conn:
                    scope(conn, tenant)
                    recent = conn.execute("""
                        SELECT id FROM tenant_events WHERE tenant_id = %s ORDER BY id DESC LIMIT 2
                    """, (tenant,)).fetchall()
                require(len(recent) == 2, "Expected two committed events to verify cursor continuity.")
                latest_cursor, resume_cursor = (row["id"] for row in recent)
                saved_event = next_event(editor, base, resume_cursor)
                require(saved_event[0] == latest_cursor and saved_event[1] == "job.updated"
                        and saved_event[2].get("job_id") == queued["job_id"]
                        and saved_event[2].get("status") == "queued",
                        "The pre-backup event cursor did not resume with the saved job.")
                outsider.call(f"{base}/models/{saved['model']}", 403)
                outsider.call(f"/api/v1/tenants/{other}/models/{saved['model']}", 404)
                outsider.call(f"/api/v1/tenants/{other}/predictions/{saved['prediction']}", 404)
                pending_sign_in = Client(API_ORIGIN)
                pending_sign_in.csrf = pending_sign_in.call("/api/v1/auth/csrf", 200)["csrf_token"]
                print("S11 passed cooperative cancellation and stopped the replay worker before backup.",
                      flush=True)

            restored, backup = backup_restore(
                migration, store, folder, parked, (tenant, other), target_migration, target_runtime,
            )
            require(not (restored.artifacts / orphan).exists(), "Unreferenced bytes entered the restore.")
            require(migrate(target_migration, target_runtime, schema) == "current", "Restored migration history differs.")
            # Reopening on the other allowed loopback origin avoids Windows TIME_WAIT on 8103.
            with api_process(restored, port=5103) as restored_origin:
                pending_sign_in.url = restored_origin
                pending = pending_sign_in.call("/api/v1/auth/login", 403, payload={
                    "email": "viewer@s04.example.com", "password": ids["password"],
                })
                require(pending["code"] == "CSRF_DENIED", "Restore accepted a pre-backup sign-in challenge.")
                for client, email in identities:
                    client.url = restored_origin
                    prior = client.call("/api/v1/me", 401)
                    require(prior["code"] == "AUTHENTICATION_REQUIRED", "Restore accepted a pre-backup session.")
                editor.call(f"{base}/events", 401)
                owner.call(inspection_route, 401, **inspection_args)
                for client, email in identities:
                    client.login(email, ids["password"])
                verify_download(viewer, base, archive_id, archive_bytes)
                verify_labeled_archive_hidden(viewer, base, saved["training"], training_file_id)
                require(verify_export(viewer, outsider, base, other, saved) == export_bytes,
                        "The restored prediction CSV changed.")
                after = {name: editor.call(f"{base}/{path}", 200) for name, path in paths.items()}
                require(before == after, "Persisted responses changed after API restart and restore.")
                require(next_event(editor, base, resume_cursor) == saved_event,
                        "The restored event stream did not resume at its original cursor.")
                outsider.call(f"{base}/monitoring-runs/{saved['report']}", 403)
                outsider.call(f"{base}/events", 403)
                foreign_base = f"/api/v1/tenants/{other}"
                foreign_id, foreign_topic, foreign_payload = next_event(outsider, foreign_base, saved_event[0])
                require(foreign_id != saved_event[0] and foreign_topic == "resync_required"
                        and foreign_payload == {"reason": "cursor_unavailable"},
                        "A restored event cursor crossed tenant boundaries.")
                viewer.call(replay_route, 403, key="s11-replay-crash", payload=replay_body)
                editor.call(replay_route, 403, key="s11-replay-crash", payload=replay_body, csrf=False)
                replayed = editor.call(replay_route, 202, key="s11-replay-crash", payload=replay_body)
                require(replayed == crash, "Restoring the database lost the original submission receipt.")
                conflict = editor.call(replay_route, 409, key="s11-replay-crash", payload=body)
                require(conflict["code"] == "IDEMPOTENCY_CONFLICT", "The restored key did not reject a changed request.")
                require(assert_job(editor, base, queued, "queued") == queued_job
                        and not editor.call(queued_predictions, 200)["items"],
                        "A queued submission changed during restore.")
                require(editor.call(replay_route, 202, key=queued_key, payload=body) == queued,
                        "Retrying the queued submission after restore returned a different receipt.")
                restored_batch = editor.call(f"{replay_route}/{queued['resource_id']}", 200)
                require(restored_batch["deployment_id"] == before["crash_batch"]["deployment_id"],
                        "The restored queued batch lost its pinned rollback deployment.")
                resumed_rows, recovery = recover_replay(restored, editor, base, crash, crash_snapshot, queued)
                print("S11 recovered the interrupted replay and scored the queued batch after restore.", flush=True)
                event_id, topic, payload = next_event(editor, base, latest_cursor)
                require(event_id > latest_cursor and topic == "job.updated"
                        and payload.get("job_id") in (queued["job_id"], crash["job_id"])
                        and payload.get("status") == "running",
                        "The restored event sequence did not continue with the worker claim.")
                queued_attempts = job_attempts(restored, tenant, UUID(queued["job_id"]))
                require(queued_attempts == ["succeeded"], "The restored queued job did not use one successful attempt.")
                new_rows = editor.call(queued_predictions, 200)["items"]
                parity_fields = ("cycle_id", "model_id", "predicted_class", "probabilities", "explanation")
                for restored_rows in (resumed_rows, new_rows):
                    require(len(restored_rows) == len(source_rows) and all(
                        all(source[key] == restored_prediction[key] for key in parity_fields)
                        for source, restored_prediction in zip(source_rows, restored_rows, strict=True)
                    ), "Restored serving did not reproduce the original rollback baseline predictions.")
                restored_browser = browser({"password": ids["password"], "tenant": ids["tenant"],
                                            "report": saved["report"], "origin": restored_origin,
                                            "dataset": saved["dataset"], "batch": saved["batch"],
                                            "recoveredBatch": queued["resource_id"], "resumedReplay": crash["resource_id"],
                                            "testInput": str(test_input),
                                            "screenshotFolder": screenshot_folder}, "restored")
                viewer.call(inspection_route, 403, **inspection_args)
                editor.call(inspection_route, 403, **inspection_args)
                owner.call(inspection_route, 403, csrf=False, **inspection_args)
                require(owner.call(inspection_route, 200, **inspection_args) == inspection,
                        "Restore changed the saved owner inspection receipt.")
                verify_private_split_manifest(restored, tenant, base, split_id, (owner, editor, viewer))
                verify_private_model_inputs(restored, tenant, base, saved["experiment"], (owner, editor, viewer))
                holdout = verify_restored_holdout(restored, tenant, owner, editor, viewer, base, saved)
                holdout["inspection_replay_verified"] = True
                holdout["assignment_download_denied_for_all_roles"] = ["consumed", "restored_consumed", "restored_sealed"]
                verify_expired_cursor(restored, editor, base, tenant)
            report = {"recorded_at": stamp.isoformat(),
                      "runtime": {"os": platform.system(), "machine": platform.machine(), "logical_cpus": os.cpu_count(),
                                  "python": platform.python_version(), "scikit_learn": version("scikit-learn")},
                      "browser": {**saved["evidence"], "restored": restored_browser},
                      "training_source_sha256": digest(training), "inference_source_sha256": digest(test_input),
                      "worker_recovery": recovery, "running_cancellation": cancellation, "backup_restore": backup,
                      "fitting_cancellation": fitting_cancellation,
                      "matched_responses": sorted(after), "restored_prediction_parity_count": len(new_rows),
                      "restored_queued_job": {"before_backup": "queued", "after_worker": "succeeded",
                                              "attempts": queued_attempts, "submission_replay_matched": True},
                      "restored_replay": "original receipt, role and CSRF checks, changed payload rejected",
                      "restored_holdout": holdout,
                      "authorized_private_archive_download_verified": True,
                      "authorized_prediction_csv_verified_before_and_after_restore": True,
                      "sealed_training_archive_download_denied": True,
                      "model_bundles_and_feature_downloads_denied_for_all_roles": ["source", "restored"],
                      "restored_event_cursor_continued": True,
                      "restored_event_cursor_expired_at_window": EVENT_WINDOW,
                      "event_protocol_source_sha256": digest(ROOT / "backend/app/events.py"),
                      "restored_sessions_required_fresh_sign_in": True,
                      "restored_pending_sign_in_challenge_denied": True,
                      "restored_event_tenant_scope_verified": True,
                      "restored_rollback_activation_used": True,
                      "signal_archive_hash_mismatch_rejected": True,
                      "unreferenced_archive_excluded": True}
    finally:
        try:
            if target_migration.database != migration.database:
                sql(target_migration, f'DROP SCHEMA IF EXISTS "{schema}" CASCADE;', "disposable S11 restore cleanup")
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
            migration, runtime = configured_logins()
            run_drill(migration, runtime, migration, runtime)
        elif sys.argv[1:] == ["--separate-database"]:
            migration, runtime = configured_logins()
            run_drill(migration, runtime, *native_restore_logins(migration, runtime))
        else:
            kind, schema, folder, port = sys.argv[1:]
            require(schema.startswith("sentinel_s11_"), "S11 processes require a disposable schema.")
            require(port in ("8103", "5103"), "S11 API processes require an assigned loopback port.")
            schema_path(schema)
            try:
                runtime = DatabaseLogin(**json.loads(os.environ.pop(RECOVERY_RUNTIME)))
            except (TypeError, ValueError, KeyError):
                raise PrerequisiteError("The recovery child needs an explicit parent connection.") from None
            require(runtime.database in (DATABASE, RECOVERY_RESTORE_DATABASE) and runtime.port == DATABASE_PORT,
                    "Unexpected recovery runtime database target.")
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
