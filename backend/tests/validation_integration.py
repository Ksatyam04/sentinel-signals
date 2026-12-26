"""Run the S04 product browser and worker against an isolated native PostgreSQL schema."""

from hashlib import file_digest
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from uuid import UUID, uuid4

from argon2 import PasswordHasher

from backend.app.api import build_app
from backend.app.database import configured_logins, literal, sql
from backend.app.migrate import migrate
from backend.app.seed import seed_workspace
from backend.app.serve import local_server
from backend.app.store import Store
from backend.app.worker import claim, publish, scope, work
from data.fixtures.synthetic_archives import exchange_members, write_synthetic_zip
from scripts.runtime import ROOT, PrerequisiteError, executable


ARCHIVE_CASES = ("valid", "sample", "unit", "rate", "channel", "traversal", "expanded", "provenance")


def require(condition, message):
    if not condition:
        raise PrerequisiteError(message)


def wait_for(condition, message, seconds=30):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        if condition():
            return
        sleep(0.1)
    raise PrerequisiteError(message)


def seed(store):
    password = token_urlsafe(24)
    encoded = PasswordHasher().hash(password)
    with store.transaction() as conn:
        tenant, profile = seed_workspace(conn, email="editor@s04.example.com", password_hash=encoded,
                                         name="Validation test", role="editor")
        seed_workspace(conn, email="viewer@s04.example.com", password_hash=encoded,
                       name="Validation test", role="viewer", tenant=tenant)
        other_tenant, other_profile = seed_workspace(conn, email="owner@s04.example.com", password_hash=encoded,
                                                    name="Second validation test")
        scope(conn, tenant)
        conn.execute("INSERT INTO sentinel_settings(tenant_id, max_expanded_mb) VALUES (%s, 1)", (tenant,))
    return {"tenant": str(tenant), "profile": str(profile), "otherTenant": str(other_tenant),
            "otherProfile": str(other_profile), "password": password}


def fixtures(folder):
    for label in ARCHIVE_CASES:
        members = exchange_members()
        if label == "sample":
            members["samples.csv"] = members["samples.csv"].replace("PS1,0,1.00", "PS1,0,NaN", 1)
        elif label in ("unit", "rate", "channel", "provenance"):
            manifest = json.loads(members["manifest.json"])
            if label == "unit":
                manifest["channels"][0]["unit"] = "psi"
            elif label == "rate":
                manifest["channels"][0]["sample_rate_hz"] = 50
            elif label == "channel":
                manifest["channels"].pop()
            else:
                manifest["provenance"] = "reference_uci447"
            members["manifest.json"] = json.dumps(manifest)
        elif label == "traversal":
            members["../outside.csv"] = "synthetic"
        elif label == "expanded":
            # Three complete cycles exceed the deliberately small test workspace cap.
            members = exchange_members(3)
        write_synthetic_zip(folder / f"{label}.zip", members)


def run_worker(store, tenant, folder, browser):
    start_marker = folder / "start-worker"
    wait_for(lambda: start_marker.exists() or browser.poll() is not None,
             "Chromium timed out before reaching the queued-job checkpoint.", 90)
    require(start_marker.exists(), "Chromium exited before reaching the queued-job checkpoint.")
    stale = claim(store, tenant, "s04-expired-attempt")
    require(stale is not None, "The queue did not contain a claimable validation job.")
    with store.transaction() as conn:
        scope(conn, tenant)
        conn.execute("""
            UPDATE job_runs SET lease_expires_at = clock_timestamp() - interval '1 second'
            WHERE tenant_id = %s AND id = %s
        """, (tenant, stale.job))
    require(not publish(store, stale, technical_error="TEST_EXPIRED_LEASE"),
            "An expired worker could publish a result.")
    for _ in range(len(ARCHIVE_CASES) + 1):  # One additional submission is cancelled before processing.
        work(store, once=True)
    (folder / "worker-done").touch()
    return stale


def verify_rows(store, tenant, folder, stale):
    observed = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    expected = {
        "valid": ("valid", "available", "succeeded", "SYNTHETIC_DATA"),
        "sample": ("quarantined", "quarantined", "failed", "INVALID_SAMPLE_VALUE"),
        "unit": ("quarantined", "quarantined", "failed", "UNIT_MISMATCH"),
        "rate": ("quarantined", "quarantined", "failed", "RATE_MISMATCH"),
        "channel": ("quarantined", "quarantined", "failed", "MISSING_CHANNEL"),
        "traversal": ("quarantined", "quarantined", "failed", "UNSAFE_MEMBER_PATH"),
        "expanded": ("quarantined", "quarantined", "failed", "EXPANDED_SIZE_LIMIT"),
        "provenance": ("quarantined", "quarantined", "failed", "INVALID_PROVENANCE"),
        "cancel": ("invalid", "quarantined", "cancelled", None),
    }
    with store.transaction() as conn:
        scope(conn, tenant)
        rows = conn.execute("""
            SELECT d.id, d.name, d.status AS dataset_status, f.id AS file_id, f.status AS file_status,
                   d.provenance, d.source_sha256, f.sha256, f.size_bytes, j.status AS job_status, j.id AS job_id,
                   d.validation_report, j.attempt_count, j.lease_token
            FROM sentinel_datasets d
            JOIN stored_files f ON (f.tenant_id, f.id) = (d.tenant_id, d.file_id)
            JOIN job_runs j ON (j.tenant_id, j.id) = (d.tenant_id, d.validation_job_id)
            WHERE d.tenant_id = %s
        """, (tenant,)).fetchall()
        require(len(rows) == len(expected), "The upload replay created an extra dataset or lost a submission.")
        require(len(list((store.artifacts / str(tenant)).glob("*.zip"))) == len(expected),
                "The upload replay left duplicate archive bytes.")
        for row in rows:
            name = row["name"]
            dataset_status, file_status, job_status, finding = expected[name]
            require(str(row["id"]) == observed[name], f"The {name} receipt did not match its persisted dataset.")
            require((row["dataset_status"], row["file_status"], row["job_status"]) ==
                    (dataset_status, file_status, job_status), f"The {name} transition did not persist.")
            require(row["lease_token"] is None, f"The {name} job retained a terminal lease.")
            path = store.archive_path(tenant, row["file_id"])
            fixture = folder / f"{'valid' if name == 'cancel' else name}.zip"
            with path.open("rb") as stored, fixture.open("rb") as submitted:
                require(file_digest(stored, "sha256").hexdigest() ==
                        file_digest(submitted, "sha256").hexdigest() == row["source_sha256"] == row["sha256"]
                        and path.stat().st_size == row["size_bytes"], f"Original bytes did not match for {name}.")
            report = row["validation_report"]
            if finding:
                require(finding in {item["code"] for item in report["findings"]},
                        f"The expected parser finding was missing for {name}.")
        require(all(row["provenance"] == "synthetic_demo" for row in rows),
                "A client upload changed the registered fixture provenance.")
        cycles = conn.execute("""
            SELECT d.name, c.source_cycle_key, c.validation_status, c.reference_target, c.findings
            FROM sentinel_cycles c JOIN sentinel_datasets d ON (d.tenant_id, d.id) = (c.tenant_id, c.dataset_id)
            ORDER BY d.name
        """).fetchall()
        require([(row["name"], row["source_cycle_key"], row["validation_status"], row["reference_target"])
                 for row in cycles] == [("sample", "synthetic-1", "quarantined", None),
                                        ("valid", "synthetic-1", "valid", None)],
                "Cycle counts, quarantine, or accepted-label boundary were wrong.")
        require(cycles[0]["findings"][0]["code"] == "INVALID_SAMPLE_VALUE", "Cycle finding did not persist.")
        attempts = conn.execute("""
            SELECT outcome FROM job_attempts WHERE tenant_id = %s AND job_id = %s ORDER BY attempt_no
        """, (tenant, stale.job)).fetchall()
        require([row["outcome"] for row in attempts] == ["lease_expired", "succeeded"],
                "The worker did not recover the expired attempt exactly once.")


def browser_and_worker(store, data, folder):
    app = build_app(store)

    @app.middleware("http")
    async def interrupt_event_stream(request, call_next):
        response = await call_next(request)
        if request.url.path.endswith("/events") and response.status_code == 200:
            cursor = request.headers.get("last-event-id")
            if cursor is not None and (folder / "observe-reconnect").exists():
                (folder / "reconnected-cursor").write_text(cursor, encoding="ascii")
            original = response.body_iterator

            async def pause_stream():
                async for chunk in original:
                    if (folder / "interrupt-sse").exists():
                        return
                    yield chunk

            response.body_iterator = pause_stream()
        return response

    # A bound socket makes the test refuse to start if the development API is already running.
    with socket.socket() as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 8103))
        server = local_server(app)
        api_thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        api_thread.start()
        try:
            wait_for(lambda: server.started, "The S04 loopback API could not start.", 12)
            payload = json.dumps({**data, "folder": str(folder)}).encode()
            tenant = UUID(data["tenant"])
            with subprocess.Popen([executable("node"), str(ROOT / "frontend/tests/validation.integration.mjs")],
                                  cwd=ROOT, stdin=subprocess.PIPE) as browser:
                try:
                    browser.stdin.write(payload)
                    browser.stdin.close()
                    stale = run_worker(store, tenant, folder, browser)
                    require(browser.wait(timeout=65) == 0, "The S04 Chromium product workflow failed.")
                    verify_rows(store, tenant, folder, stale)
                finally:
                    if browser.poll() is None:
                        browser.kill()
        finally:
            server.should_exit = True
            api_thread.join(timeout=12)
            require(not api_thread.is_alive(), "The disposable API did not stop.")


def main():
    require((ROOT / "dist" / "index.html").is_file(), "Build the frontend before running S04 checks.")
    migration, runtime = configured_logins()
    schema = f"sentinel_s04_{uuid4().hex}"
    sql(migration, rf"""
        BEGIN;
        CREATE SCHEMA "{schema}";
        SELECT format('GRANT USAGE ON SCHEMA %I TO %I', '{schema}', r.rolname)
        FROM pg_roles AS r WHERE r.rolname = {literal(runtime.username)}
        \gexec
        COMMIT;
    """, "disposable S04 schema setup")
    try:
        require(migrate(migration, runtime, schema) == "created" and migrate(migration, runtime, schema) == "current",
                "The S04 disposable schema did not apply and recheck the full migration chain.")
        from backend.tests.database_integration import verify_catalog
        verify_catalog(runtime, schema)
        cache = ROOT / ".cache"
        cache.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="s04-test-", dir=cache) as temporary:
            folder = Path(temporary)
            fixtures(folder)
            browser_and_worker(Store(runtime, schema, folder / "uploads"), seed(Store(migration, schema)), folder)
        print(f"S04 verified SHA-256 and {len(ARCHIVE_CASES)} validation reports, including rejected reference "
              "provenance, plus cancellation, stale lease fencing and tenant scope.")
    finally:
        sql(migration, f'DROP SCHEMA "{schema}" CASCADE;', "disposable S04 schema cleanup")


if __name__ == "__main__":
    try:
        main()
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except Exception as error:
        # Local paths, passwords, raw rows and unfiltered PostgreSQL output stay private.
        print(f"S04 integration could not finish ({type(error).__name__}).", file=sys.stderr)
        sys.exit(1)
