"""Exercise measured and simulated reports through the native API, worker and PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from csv import DictReader
from datetime import datetime, timezone
from io import TextIOWrapper
import json
from math import fsum
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from uuid import UUID, uuid4
from zipfile import ZipFile

from argon2 import PasswordHasher
import numpy as np
from psycopg.errors import CheckViolation, ForeignKeyViolation, InsufficientPrivilege
from scipy.stats import ks_2samp

from backend.app.archives import EXCHANGE_FORMAT
from backend.app.compatibility import CHANNEL_BY_ID
from backend.app.database import configured_logins, literal, sql
from backend.app.development_worker import claim, publish
from backend.app.experiment_artifacts import digest_file, read_artifact, read_json
from backend.app.experiment_store import split_input
from backend.app.features import FEATURE_PROFILES
from backend.app.migrate import migrate
from backend.app.monitoring_worker import save_report
from backend.app.seed import seed_workspace
from backend.app.store import Store
from backend.app.worker import scope, work
from backend.tests.experiment_integration import Client, assert_job, fixture, serve, upload
from backend.tests.registry_integration import feature_and_split
from backend.tests.validation_integration import require, seed
from data.fixtures.synthetic_archives import exchange_members, write_synthetic_zip
from scripts.runtime import ROOT, PrerequisiteError, executable


COUNT = 66
OFFSET = "ps1_mean_offset_1_bar"
FULL_PROFILE = "full_physical_v1"


def bootstrap(store, editor, owner, ids, folder, base):
    asset = editor.call(f"{base}/assets", 201, key="s10-asset", payload={
        "identifier": "s10-test-equipment", "name": "Generated hydraulic fixture", "profile_id": ids["profile"],
        "provenance": "user_declared",
    })["id"]
    training = fixture(folder / "training.zip", cycle_count=COUNT)
    large = fixture(folder / "large.zip", cycle_count=COUNT, seed=448)
    # Exercise the user-declared provenance branch with generated data in this schema.
    with ZipFile(large, "a") as archive:
        archive.comment = b""
    full_reference = fixture(folder / "full-reference.zip", seed=449,
                             channels=tuple(CHANNEL_BY_ID[sensor] for sensor in FEATURE_PROFILES[FULL_PROFILE]))
    small_members = exchange_members(4)
    manifest = json.loads(small_members["manifest.json"])
    manifest["provenance"] = "user_declared"
    small_members["manifest.json"] = json.dumps(manifest)
    small = write_synthetic_zip(folder / "small.zip", small_members)
    synthetic = write_synthetic_zip(folder / "synthetic.zip", exchange_members(2))

    datasets = {}
    for tag, path, asset_id, fmt in (
        ("training", training, None, "uci447_zip"), ("large", large, asset, "uci447_zip"),
        ("small", small, asset, EXCHANGE_FORMAT), ("synthetic", synthetic, asset, EXCHANGE_FORMAT),
        ("full-reference", full_reference, None, "uci447_zip"),
    ):
        receipt = upload(editor, ids["tenant"], ids["profile"], path, f"s10-{tag}", asset_id=asset_id, archive_format=fmt)
        work(store, once=True)
        assert_job(editor, base, receipt, "succeeded")
        datasets[tag] = receipt["resource_id"]
    feature, split = feature_and_split(store, editor, base, datasets["training"], "s10", 447)
    model = freeze_dummy(store, editor, base, feature, split, "s10-primary")
    full_feature, full_split = feature_and_split(store, editor, base, datasets["full-reference"],
                                                 "s10-full", 449, profile=FULL_PROFILE)
    incompatible_reference = freeze_dummy(store, editor, base, full_feature, full_split, "s10-full")
    evaluation = owner.call(f"{base}/models/{model}/evaluations", 202, key="s10-exploratory", payload={
        "split_protocol_id": split, "scope": "exploratory", "limitations": "Generated fixture only.",
        "external_exposure": {"status": "none_declared", "notes": ""},
    })
    work(store, once=True)
    assert_job(owner, base, evaluation, "succeeded")
    owner.call(f"{base}/assets/{asset}/deployments", 201, key="s10-deploy", payload={
        "model_id": model, "evaluation_id": evaluation["resource_id"], "reason": "Generated monitoring verification.",
    })
    return asset, datasets, model, split, incompatible_reference


def freeze_dummy(store, editor, base, feature, split, tag):
    experiment = editor.call(f"{base}/experiments", 202, key=f"{tag}-fit-dummy", payload={
        "feature_set_id": feature, "split_protocol_id": split, "candidates": [{"algorithm": "dummy"}],
        "resource_budget": {"cpu_threads": 1, "max_seconds": 60, "max_candidates": 1},
    })
    work(store, once=True)
    assert_job(editor, base, experiment, "succeeded")
    model, = editor.call(f"{base}/experiments/{experiment['resource_id']}", 200)["candidate_model_ids"]
    card = editor.call(f"{base}/models/{model}", 200)
    editor.call(f"{base}/models/{model}/freeze", 200, key=f"{tag}-freeze",
                payload={"expected_artifact_sha256": card["artifact_sha256"]})
    return model


def write_label(editor, owner, base, prediction, tag, target, decision=None):
    request = editor.call(f"{base}/predictions/{prediction['id']}/label-requests", 201, key=f"s10-request-{tag}",
                          payload={"question": "Inspect the generated cycle evidence."})
    annotation = editor.call(f"{base}/label-requests/{request['id']}/annotations", 201, key=f"s10-submit-{tag}",
                             payload={"target": target, "source": f"Generated inspection {tag}", "notes": ""})
    if decision is not None:
        owner.call(f"{base}/annotations/{annotation['id']}/review", 200, key=f"s10-review-{tag}",
                   payload={"decision": decision, "reason": "Checked the fixture evidence."})


def check_distributions(store, tenant, split_id, folder, report):
    with store.transaction() as conn:
        scope(conn, tenant)
        split = split_input(conn, tenant, UUID(split_id))
    manifest = read_json(read_artifact(store, tenant, split["assignments_file_id"], split["assignment_sha256"], "json"))

    def means(filename):
        with ZipFile(folder / filename) as archive:
            return np.loadtxt(archive.open("PS1.txt"), delimiter="\t").mean(axis=1)

    training, batch = means("training.zip"), means("large.zip")
    development = [training[int(entry["cycle_key"]) - 1] for entry in manifest["assignments"]
                   if entry["validation_fold"] is not None]
    metric = next(item for item in report["distribution_metrics"] if item["feature"] == "PS1__mean")
    hist = metric["histogram"]
    require(metric["status"] == "available" and metric["unit"] == "bar"
            and metric["batch_count"] == len(batch) == COUNT
            and metric["reference_count"] == report["reference"]["cycle_count"] == len(development)
            and 50 <= len(development) < COUNT and sum(hist["batch"]) == COUNT
            and sum(hist["reference"]) == len(development)
            and np.isclose(metric["ks_statistic"], ks_2samp(batch, development).statistic),
            "Histogram counts or KS distance differ from the independent development-only sample.")
    require(report["quality"]["prediction_count"] == report["quality"]["accepted_cycles"] == COUNT
            and report["quality"]["quarantined_cycles"] == 0 and report["quality"]["runtime_seconds"] > 0
            and sum(report["quality"]["predicted_class_counts"]) == COUNT
            and report["reference"]["split_sha256"] == split["assignment_sha256"],
            "Batch quality totals or frozen reference lineage differ from persisted inputs.")
    return {"batch_cycles": COUNT, "development_cycles": len(development)}


def check_pressure_offset(path, plain, shifted):
    samples = {}
    with ZipFile(path) as archive, TextIOWrapper(archive.open("samples.csv"), encoding="utf-8") as source:
        for row in DictReader(source):
            if row["sensor_id"] == "PS1":
                samples.setdefault(row["cycle_id"], []).append(float(row["value"]))
    means = np.array([fsum(values) / len(values) for values in samples.values()])
    for comparison, values in ((plain, means), (shifted, means + 1)):
        metric = next(item for item in comparison["distribution_metrics"] if item["feature"] == "PS1__mean")
        hist = metric["histogram"]
        require(metric["batch_count"] == len(means) == 4
                and hist["batch"] == np.histogram(values, bins=hist["edges"])[0].tolist()
                and sum(hist["batch"]) == len(means),
                "The replay histogram differs from the independently computed pressure means and offset.")


def verify_http(store, manager, identities, folder):
    tenant = UUID(identities["tenant"])
    base = f"/api/v1/tenants/{tenant}"
    other = f"/api/v1/tenants/{identities['otherTenant']}"
    runs = f"{base}/monitoring-runs"
    password = identities["password"]
    with serve(store) as url:
        editor, owner, viewer, outsider = (Client(url) for _ in range(4))
        for client, email in ((editor, "editor@s04.example.com"), (owner, "owner@s10.example.com"),
                              (viewer, "viewer@s04.example.com"), (outsider, "owner@s04.example.com")):
            client.login(email, password)
        asset, datasets, model, split, incompatible_reference = bootstrap(store, editor, owner, identities, folder, base)

        def infer(tag, dataset, replay=False):
            receipt = editor.call(f"{base}/inference-batches", 202, key=f"s10-inference-{tag}", payload={
                "asset_id": asset, "dataset_id": datasets[dataset], "model_id": model,
                "mode": "paced_replay" if replay else "batch", "acknowledge_external_domain": True,
                **({"replay_interval_ms": 100} if replay else {}),
            })
            body = {"batch_id": receipt["resource_id"], "reference_model_id": model}
            editor.call(runs, 409, key=f"s10-pending-{tag}", payload=body)
            require(not any(row["id"] == body["batch_id"]
                            for row in viewer.call(f"{base}/inference-batches?completed=true", 200)["items"]),
                    "A queued batch appeared among completed report inputs.")
            work(store, once=True)
            assert_job(editor, base, receipt, "succeeded")
            return body

        def finish(tag, body):
            receipt = editor.call(runs, 202, key=f"s10-{tag}", payload=body)
            work(store, once=True)
            assert_job(viewer, base, receipt, "succeeded")
            return viewer.call(f"{runs}/{receipt['resource_id']}", 200)

        large = infer("large", "large")
        small = infer("small", "small")
        replay = infer("replay", "small", replay=True)
        synthetic = infer("synthetic", "synthetic")
        saved = viewer.call(f"{base}/inference-batches?simulation=true&completed=true", 200)["items"]
        require({row["id"] for row in saved} == {replay["batch_id"], synthetic["batch_id"]},
                "The completed simulation picker mixed inference scopes.")

        viewer.call(runs, 403, key="s10-viewer-submit", payload=large)
        outsider.call(runs, 403, key="s10-outsider-submit", payload=large)
        editor.call(runs, 403, key="s10-no-csrf", payload=large, csrf=False)
        editor.call(runs, 400, payload=large)
        outsider.call(f"{other}/monitoring-runs", 404, key="s10-other-batch", payload=large)
        for invalid in ("batch_id", "reference_model_id"):
            editor.call(runs, 404, key=f"s10-missing-{invalid}", payload={**large, invalid: str(uuid4())})
        editor.call(runs, 422, key="s10-offset-measured", payload={**large, "perturbation": OFFSET})

        receipt = editor.call(runs, 202, key="s10-large", payload=large)
        path = f"{runs}/{receipt['resource_id']}"
        pending = viewer.call(path, 200)
        require(pending["job_status"] == "queued" and pending["quality"] is None, "Pending report contains results.")
        require(editor.call(runs, 202, key="s10-large", payload=large) == receipt, "Monitoring replay duplicated a job.")
        editor.call(runs, 409, key="s10-large", payload=small)
        with manager.transaction() as conn:
            conn.execute("UPDATE memberships SET role = 'viewer' WHERE tenant_id = %s AND user_id IN "
                         "(SELECT id FROM users WHERE email = 'editor@s04.example.com')", (tenant,))
        editor.call(runs, 403, key="s10-large", payload=large)
        with manager.transaction() as conn:
            conn.execute("UPDATE memberships SET role = 'editor' WHERE tenant_id = %s AND user_id IN "
                         "(SELECT id FROM users WHERE email = 'editor@s04.example.com')", (tenant,))
        outsider.call(f"{other}/monitoring-runs/{receipt['resource_id']}", 404)
        editor.call(f"{other}/monitoring-runs/{receipt['resource_id']}", 403)

        stale = claim(store, tenant, "s10-expired")
        with store.transaction() as conn:
            scope(conn, tenant)
            conn.execute("UPDATE job_runs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id = %s",
                         (stale.job,))
        require(not publish(store, stale, total=1, save=lambda conn: save_report(conn, stale, {"stale": True})),
                "An expired worker published a report.")
        work(store, once=True)
        assert_job(viewer, base, receipt, "succeeded")
        large_report = viewer.call(path, 200)
        counts = check_distributions(store, tenant, split, folder, large_report)
        require(large_report["accepted_label_count"] == 0 and large_report["label_backed_metrics"] is None,
                "Generated archive labels were used as measured ground truth.")

        rows = viewer.call(f"{base}/predictions?batch_id={small['batch_id']}", 200)["items"]
        replay_rows = viewer.call(f"{base}/predictions?batch_id={replay['batch_id']}", 200)["items"]
        editor.call(f"{base}/predictions/{rows[0]['id']}/acknowledgements", 200,
                    key="s10-acknowledge", payload={"note": "Fixture reviewed."})
        write_label(editor, owner, base, rows[1], "pending", rows[1]["predicted_class"])
        write_label(editor, owner, base, rows[2], "rejected", rows[2]["predicted_class"], "rejected")
        write_label(editor, owner, base, replay_rows[3], "simulation-only", rows[3]["predicted_class"], "accepted")
        empty = finish("small-unlabeled", small)
        require(empty["accepted_label_count"] == 0 and empty["label_backed_metrics"] is None
                and empty["label_coverage"]["sources"] == [],
                "Acknowledged, submitted, rejected, or replay-only labels entered measured accuracy.")
        require(all(item["status"] == "insufficient_samples" and item["ks_statistic"] is None
                    and item["batch_count"] == 4 and sum(item["histogram"]["batch"]) == 4
                    for item in empty["distribution_metrics"]), "Small samples did not retain counts and suppress KS.")
        incompatible = finish("small-incompatible", {**small, "reference_model_id": incompatible_reference})
        require(incompatible["served_model_id"] == model and incompatible["reference_model_id"] == incompatible_reference
                and "MISSING_CHANNEL" in incompatible["reference"]["compatibility_codes"]
                and incompatible["quality"]["prediction_count"] == 4
                and all(item["status"] == "incompatible" and item["reference_count"] > 0
                        and all(item[key] is None for key in ("ks_statistic", "histogram", "batch_count",
                                                             "batch_missing_fraction"))
                        for item in incompatible["distribution_metrics"]),
                "An incompatible frozen reference did not preserve counts and mark the comparison unavailable.")

        write_label(editor, owner, base, rows[0], "measured-correct", rows[0]["predicted_class"], "accepted")
        write_label(editor, owner, base, replay_rows[0], "simulation-correction",
                    (rows[0]["predicted_class"] + 1) % 3, "accepted")
        write_label(editor, owner, base, rows[3], "measured-incorrect",
                    (rows[3]["predicted_class"] + 1) % 3, "accepted")
        measured = finish("small-labeled", small)
        stats, coverage = measured["label_backed_metrics"], measured["label_coverage"]
        require(measured["accepted_label_count"] == 2 and stats["correct_count"] == 1 and stats["accuracy"] == 0.5
                and sum(row["support"] for row in stats["class_metrics"]) == 2 and coverage["fraction"] == 0.5
                and coverage["median_review_seconds"] >= 0
                and {row["source"] for row in coverage["sources"]} ==
                {"Generated inspection measured-correct", "Generated inspection measured-incorrect"}
                and viewer.call(f"{runs}/{empty['id']}", 200) == empty,
                "Measured accuracy, class support, provenance or snapshot isolation is incorrect.")

        plain = finish("replay-plain", replay)
        shifted = finish("replay-offset", {**replay, "perturbation": OFFSET})
        unavailable = finish("replay-offset-incompatible", {**replay, "perturbation": OFFSET,
                                                            "reference_model_id": incompatible_reference})
        synthetic_report = finish("synthetic", synthetic)
        require(all(result["simulation"] and result["accepted_label_count"] is None
                    and result["label_backed_metrics"] is None and result["label_coverage"] is None
                    for result in (plain, shifted, unavailable, synthetic_report)),
                "Simulation reports contain measured accuracy.")
        require(unavailable["reference"]["compatibility_codes"] and all(
            item["status"] == "incompatible" and item["histogram"] is None
            for item in unavailable["distribution_metrics"]), "An incompatible offset produced distributions.")
        check_pressure_offset(folder / "small.zip", plain, shifted)
        baseline = {row["feature"]: row for row in plain["distribution_metrics"]}
        changed = {row["feature"]: row for row in shifted["distribution_metrics"]}
        require(changed["PS1__mean"]["histogram"] != baseline["PS1__mean"]["histogram"]
                and all(row == baseline[name] for name, row in changed.items() if name != "PS1__mean")
                and shifted["quality"] == plain["quality"] and viewer.call(f"{runs}/{measured['id']}", 200) == measured,
                "The +1 bar simulation changed other features, predictions, or the saved measured snapshot.")

        actual = viewer.call(runs, 200)["items"]
        what_if = viewer.call(f"{runs}?simulation=true", 200)["items"]
        require({row["id"] for row in actual} == {measured["id"], empty["id"], large_report["id"], incompatible["id"]}
                and sum(row["quality"]["prediction_count"] for row in actual) == COUNT + 12
                and {row["id"] for row in what_if} == {plain["id"], shifted["id"], unavailable["id"],
                                                     synthetic_report["id"]},
                "Measured and simulated report lists are not disjoint.")
        first = viewer.call(f"{runs}?limit=1", 200)
        require(viewer.call(f"{runs}?cursor={first['next_cursor']}", 200)["items"] == actual[1:],
                "Measured history failed stable pagination.")
        viewer.call(f"{runs}?cursor={shifted['id']}", 404)
        cancelled = editor.call(runs, 202, key="s10-cancelled", payload=large)
        editor.call(f"{base}/jobs/{cancelled['job_id']}/cancel", 200, key="s10-cancel", payload={"reason": "Fixture."})
        work(store, once=True)
        require(viewer.call(f"{runs}/{cancelled['resource_id']}", 200)["job_status"] == "cancelled",
                "Cancelling a queued comparison did not stop the report.")

    with store.transaction() as conn:
        require(conn.execute("SELECT count(*) AS n FROM sentinel_monitoring_runs").fetchone()["n"] == 0,
                "A report bypassed forced RLS without tenant scope.")
        scope(conn, UUID(identities["otherTenant"]))
        require(conn.execute("SELECT count(*) AS n FROM sentinel_monitoring_runs").fetchone()["n"] == 0,
                "Another tenant read committed monitoring results.")
        scope(conn, tenant)
        atomic = conn.execute("""
            SELECT count(*) AS n FROM sentinel_monitoring_runs r
            JOIN tenant_events e ON r.tenant_id = e.tenant_id AND e.payload->>'job_id' = r.job_id::text
            WHERE r.id = %s AND e.payload->>'status' = 'succeeded' AND r.xmin = e.xmin
        """, (measured["id"],)).fetchone()["n"]
        require(atomic == 1, "Report and success event were not published in the same transaction.")
    try:
        with store.transaction() as conn:
            scope(conn, tenant)
            conn.execute("""
                INSERT INTO sentinel_monitoring_runs (tenant_id, batch_id, reference_model_id, job_id, simulation)
                SELECT tenant_id, id, model_id, job_id, true FROM sentinel_inference_batches WHERE id = %s
            """, (small["batch_id"],))
    except ForeignKeyViolation:
        pass
    else:
        raise PrerequisiteError("The ordinary runtime role inserted a simulation report for a measured batch.")
    for column, error in (("simulation = true", InsufficientPrivilege), ("report = '{\"overwrite\":true}'", CheckViolation)):
        try:
            with store.transaction() as conn:
                scope(conn, tenant)
                conn.execute(f"UPDATE sentinel_monitoring_runs SET {column} WHERE id = %s", (measured["id"],))
        except error:
            continue
        raise PrerequisiteError("The ordinary runtime role rewrote an immutable report.")
    with serve(store) as url:
        viewer = Client(url)
        viewer.login("viewer@s04.example.com", password)
        require(viewer.call(f"{runs}/{measured['id']}", 200) == measured, "Report changed across API restart.")
    return counts, {"measured": measured["id"], "unavailable": unavailable["id"],
                    "smallBatch": small["batch_id"], "replayBatch": replay["batch_id"]}


def browser_test(store, data):
    stop = Event()

    def worker():
        while not stop.is_set():
            work(store, once=True)
            stop.wait(0.15)

    with serve(store, port=8103), ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(worker)
        try:
            result = subprocess.run([executable("node"), "frontend/tests/monitoring.integration.mjs"],
                                    input=json.dumps(data).encode(), cwd=ROOT, timeout=240)
        finally:
            stop.set()
        running.result()
    require(result.returncode == 0, "The S10 Chromium workflow failed.")


def main(browser=False):
    migration, runtime = configured_logins()
    schema = f"sentinel_s10_{uuid4().hex}"
    sql(migration, rf"""
        BEGIN;
        CREATE SCHEMA "{schema}";
        SELECT format('GRANT USAGE ON SCHEMA %I TO %I', '{schema}', rolname)
        FROM pg_roles WHERE rolname = {literal(runtime.username)}
        \gexec
        COMMIT;
    """, "disposable S10 schema setup")
    try:
        require(migrate(migration, runtime, schema) == "created" and migrate(migration, runtime, schema) == "current",
                "The S10 clean migration or its rerun failed.")
        manager = Store(migration, schema)
        identities = seed(manager)
        tenant = UUID(identities["tenant"])
        with manager.transaction() as conn:
            seed_workspace(conn, email="owner@s10.example.com", password_hash=PasswordHasher().hash(identities["password"]),
                           name="Monitoring verification", tenant=tenant)
            scope(conn, tenant)
            conn.execute("UPDATE sentinel_settings SET max_expanded_mb = 32 WHERE tenant_id = %s", (tenant,))
        (ROOT / ".cache").mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="s10-test-", dir=ROOT / ".cache") as scratch:
            folder = Path(scratch)
            store = Store(runtime, schema, folder / "artifacts")
            counts, browser_data = verify_http(store, manager, identities, folder)
            if browser:
                browser_test(store, {**browser_data, "password": identities["password"]})
            counts["fixture_sha256"] = {path.name: digest_file(path) for path in sorted(folder.glob("*.zip"))}
        print("S10 PostgreSQL and HTTP passed development-only histograms and KS, insufficient samples, "
              "accepted-label accuracy, simulation isolation, lease recovery, cancellation, RLS and restart.")
        evidence = ROOT / "logs" / f"s10-monitoring-{datetime.now(timezone.utc):%Y%m%dT%H%M%S.%fZ}.json"
        evidence.parent.mkdir(exist_ok=True)
        evidence.write_text(json.dumps({**counts, "browser_verified": browser}, indent=2) + "\n", encoding="utf-8")
        print(f"S10 generated verification receipt: {evidence.relative_to(ROOT)}")
    finally:
        sql(migration, f'DROP SCHEMA "{schema}" CASCADE;', "disposable S10 schema cleanup")


if __name__ == "__main__":
    try:
        main("--browser" in sys.argv[1:])
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
