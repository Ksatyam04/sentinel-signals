"""Exercise S08 on native PostgreSQL using only generated hydraulic fixtures."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from uuid import UUID, uuid4

import numpy as np
from argon2 import PasswordHasher
from psycopg.errors import CheckViolation, UniqueViolation

from backend.app.archives import EXCHANGE_FORMAT
from backend.app.database import configured_logins, literal, sql
from backend.app.development_fit import estimator
from backend.app.development_worker import claim
from backend.app.experiment_artifacts import digest_file
from backend.app.experiment_inputs import project_development, read_features
from backend.app.experiment_store import dataset_input, feature_input, label_source, split_input
from backend.app.features import extract_archive_features
from backend.app.inference_worker import run_inference
from backend.app.migrate import migrate
from backend.app.seed import seed_workspace
from backend.app.store import Store
from backend.app.worker import scope, work
from backend.tests.experiment_integration import Client, assert_job, fixture, serve, upload
from backend.tests.registry_integration import feature_and_split, race
from backend.tests.validation_integration import require, seed, wait_for
from data.fixtures.synthetic_archives import exchange_members, write_synthetic_zip
from scripts.runtime import ROOT, PrerequisiteError, executable


def exchange(path, *, unknown=False, provenance="user_declared"):
    members = exchange_members(4)
    manifest = json.loads(members["manifest.json"])
    manifest.update(provenance=provenance, domain_notes="Invented test cycles exercising inference scope.")
    if unknown:
        manifest["channels"].append({"sensor_id": "UNKNOWN", "unit": "bar", "sample_rate_hz": 100,
                                     "samples_per_cycle": 6000})
    members["manifest.json"] = json.dumps(manifest)
    members["samples.csv"] = members["samples.csv"].replace("synthetic-", "fixture-cycle-")
    del members["labels.csv"]
    return write_synthetic_zip(path, members)


def bootstrap(store, editor, owner, identities, folder):
    tenant, profile = identities["tenant"], identities["profile"]
    base = f"/api/v1/tenants/{tenant}"
    asset = editor.call(f"{base}/assets", 201, key="s08-asset", payload={
        "identifier": "s08-external-rig", "name": "Fixture hydraulic rig", "profile_id": profile,
        "provenance": "user_declared",
    })["id"]
    inputs = []
    for tag, path, fmt, status in (
        ("training", fixture(folder / "training.zip"), "uci447_zip", "succeeded"),
        ("new-rig", exchange(folder / "new-rig.zip"), EXCHANGE_FORMAT, "succeeded"),
        ("unknown", exchange(folder / "unknown.zip", unknown=True), EXCHANGE_FORMAT, "failed"),
        ("simulation", exchange(folder / "simulation.zip", provenance="synthetic_demo"), EXCHANGE_FORMAT, "succeeded"),
    ):
        job = upload(editor, tenant, profile, path, tag, asset_id=asset, archive_format=fmt)
        work(store, once=True)
        assert_job(editor, base, job, status)
        inputs.append(job["resource_id"])
    training, target, unknown, simulation = inputs
    feature_id, split_id = feature_and_split(store, editor, base, training, "s08", 447)
    candidates = [{"algorithm": "dummy"}, {"algorithm": "logistic_regression", "regularization_c": 1.0},
                  {"algorithm": "random_forest", "n_estimators": 10, "max_depth": 3}]
    experiment = editor.call(f"{base}/experiments", 202, key="s08-fit-models", payload={
        "feature_set_id": feature_id, "split_protocol_id": split_id, "candidates": candidates,
        "resource_budget": {"cpu_threads": 1, "max_seconds": 60, "max_candidates": 3},
    })
    work(store, once=True)
    assert_job(editor, base, experiment, "succeeded")
    versions = editor.call(f"{base}/experiments/{experiment['resource_id']}", 200)["candidate_model_ids"]
    releases = {}
    for model, config in zip(versions, candidates, strict=True):
        info = editor.call(f"{base}/models/{model}", 200)
        editor.call(f"{base}/models/{model}/freeze", 200, key=f"freeze-{model}",
                    payload={"expected_artifact_sha256": info["artifact_sha256"]})
        evaluation = owner.call(f"{base}/models/{model}/evaluations", 202, key=f"evaluate-{model}", payload={
            "split_protocol_id": split_id, "scope": "exploratory", "limitations": "Invented hydraulic samples only.",
            "external_exposure": {"status": "none_declared", "notes": ""},
        })
        work(store, once=True)
        assert_job(editor, base, evaluation, "succeeded")
        releases[config["algorithm"]] = (model, evaluation["resource_id"], config)
    return asset, training, target, unknown, simulation, feature_id, split_id, releases


def publish_release(owner, base, asset, release):
    model, evaluation, _ = release
    return owner.call(f"{base}/assets/{asset}/deployments", 201, key=f"activate-{model}", payload={
        "model_id": model, "evaluation_id": evaluation, "reason": "Activate generated fixture release.",
    })["id"]


def check_predictions(viewer, base, batch, expected_model, method, *, mode="batch"):
    path = f"{base}/predictions?batch_id={batch}&limit=2"
    first = viewer.call(path, 200)
    second = viewer.call(f"{path}&cursor={first['next_cursor']}", 200)
    rows = first["items"] + second["items"]
    require(len(rows) == len({row["cycle_id"] for row in rows}) == 4
            and [row["ordinal"] for row in rows] == [1, 2, 3, 4] and second["next_cursor"] is None,
            "Prediction identities, order or pagination are incorrect.")
    for row in rows:
        explanation = row["explanation"]
        require(viewer.call(f"{base}/predictions/{row['id']}", 200) == row
                and row["model_id"] == explanation["model_id"] == expected_model
                and row["predicted_class"] == explanation["predicted_class"]
                and explanation["method"] == method and explanation["method_version"] == "1"
                and row["mode"] == mode and row["simulation"] == (mode == "paced_replay")
                and row["evaluation_scope"] == "exploratory"
                and np.isclose(sum(row["probabilities"]), 1) and row["accepted_label"] is None
                and row["acknowledged_at"] is None and "External domain" in row["scope_warning"],
                "A persisted prediction lost scope, identity, explanation or human-label separation.")
    return rows


def train_parity_references(store, tenant, training, folder, feature_id, split_id, releases):
    with store.transaction() as conn:
        scope(conn, tenant)
        dataset = dataset_input(conn, tenant, UUID(training))
        source = label_source(conn, tenant, dataset)
        feature = feature_input(conn, tenant, UUID(feature_id))
        split = split_input(conn, tenant, UUID(split_id))
    batch = read_features(store, tenant, feature)
    _, development = project_development(store, tenant, split, source, batch)
    sample, _ = extract_archive_features(folder / "new-rig.zip", scratch_dir=folder)
    x = np.asarray([row.predictors for row in sample.rows])
    columns = {column.name: (index, column.unit) for index, column in enumerate(sample.columns)}
    references = {}
    for algorithm, (_, _, config) in releases.items():
        model = estimator(config, 447).fit([row["features"] for row in development],
                                           [row["label"] for row in development])
        references[algorithm] = (model, x, model.predict(x), model.predict_proba(x), columns)
    return references


def verify_parity(rows, reference):
    model, x, classes, probabilities, columns = reference
    require([row["predicted_class"] for row in rows] == classes.tolist()
            and np.allclose([row["probabilities"] for row in rows], probabilities, atol=1e-12, rtol=1e-10),
            "Served classes or probabilities differ from the independent scikit-learn refit.")
    for index, row in enumerate(rows):
        explanation, chosen = row["explanation"], row["predicted_class"]
        features = explanation["features"]
        for item in features:
            column, unit = columns[item["feature"]]
            require(unit == item["unit"] and np.isclose(x[index, column], item["value"]),
                    "Explanation features lost their native unit or input value.")
        if explanation["method"] == "logistic_score_contribution":
            score = explanation["intercept"] + explanation["omitted_contribution"] + sum(
                item["contribution"] for item in features)
            require(np.isclose(score, model.decision_function(x)[index, chosen]),
                    "Logistic explanation does not reconstruct the chosen class logit.")
        elif explanation["method"] == "perturbation_sensitivity":
            for item in features:
                perturbed = x[index].copy()
                perturbed[columns[item["feature"]][0]] = item["perturbed_value"]
                delta = model.predict_proba([perturbed])[0, chosen] - probabilities[index, chosen]
                require(np.isclose(delta, item["contribution"]), "Forest vote sensitivity does not match the probe.")
        else:
            require(not features, "A feature-free baseline claimed sensor contributions.")


def verify_prediction_constraints(store, tenant, prediction):
    for field, value in (("model_id", str(uuid4())), ("predicted_class", str((prediction["predicted_class"] + 1) % 3))):
        try:
            with store.transaction() as conn:
                scope(conn, tenant)
                conn.execute("""
                    UPDATE sentinel_predictions SET explanation = explanation || jsonb_build_object(%s::text, %s::text)
                    WHERE tenant_id = %s AND id = %s
                """, (field, value, tenant, UUID(prediction["id"])))
        except CheckViolation:
            continue
        raise PrerequisiteError(f"The database accepted a mismatched explanation {field}.")
    try:
        with store.transaction() as conn:
            scope(conn, tenant)
            conn.execute("""
                INSERT INTO sentinel_predictions (tenant_id, batch_id, dataset_id, cycle_id, model_id, ordinal,
                    predicted_class, probabilities, scope_warning, explanation)
                SELECT tenant_id, batch_id, dataset_id, cycle_id, model_id, ordinal + 100,
                    predicted_class, probabilities, scope_warning, explanation FROM sentinel_predictions
                WHERE tenant_id = %s AND id = %s
            """, (tenant, UUID(prediction["id"])))
    except UniqueViolation:
        return
    raise PrerequisiteError("The database accepted a second prediction for the same batch and cycle.")


def verify_publication_transaction(store, tenant, receipt, expected_joined):
    with store.transaction() as conn:
        scope(conn, tenant)
        result = conn.execute("""
            SELECT count(*) AS predictions, count(*) FILTER (WHERE p.xmin = e.xmin) AS joined
            FROM sentinel_predictions p JOIN tenant_events e ON e.tenant_id = p.tenant_id
            WHERE p.tenant_id = %s AND p.batch_id = %s AND e.topic = 'job.updated'
                AND e.payload->>'job_id' = %s AND e.payload->>'status' = 'succeeded'
        """, (tenant, UUID(receipt["resource_id"]), receipt["job_id"])).fetchone()
    require(result == {"predictions": 4, "joined": expected_joined},
            "Final prediction publication and the durable success event did not commit together.")


def verify_http(store, identities, folder):
    tenant = UUID(identities["tenant"])
    base = f"/api/v1/tenants/{tenant}"
    other = f"/api/v1/tenants/{identities['otherTenant']}"
    with serve(store) as url:
        editor, peer, viewer, owner, outsider = (Client(url) for _ in range(5))
        for client, email in ((editor, "editor@s04.example.com"), (peer, "editor@s04.example.com"),
                              (viewer, "viewer@s04.example.com"), (owner, "owner@s08.example.com"),
                              (outsider, "owner@s04.example.com")):
            client.login(email, identities["password"])
        asset, training, target, unknown, simulation, features, split, releases = bootstrap(
            store, editor, owner, identities, folder)
        references = train_parity_references(store, tenant, training, folder, features, split, releases)
        logistic = releases["logistic_regression"]
        deployment = publish_release(owner, base, asset, logistic)
        preview = f"{base}/compatibility-checks"
        batches = f"{base}/inference-batches"
        body = {"asset_id": asset, "dataset_id": target, "model_id": logistic[0], "mode": "batch",
                "acknowledge_external_domain": True}
        identity = {"model_id": logistic[0], "dataset_id": target}
        viewer.call(preview, 403, key="s08-preview", payload=identity)
        editor.call(preview, 403, key="s08-preview", payload=identity, csrf=False)
        editor.call(preview, 400, payload=identity)
        compatible = editor.call(preview, 200, key="s08-preview", payload=identity)
        require(compatible["schema_compatible"] and not compatible["validated_domain"]
                and "External domain" in compatible["scope_warning"], "Schema fit incorrectly confirmed physical scope.")
        rejected = editor.call(preview, 200, key="s08-unknown", payload={**identity, "dataset_id": unknown})
        require(not rejected["schema_compatible"] and any(
            item["code"] == "UNKNOWN_CHANNEL" and item["sensor_id"] == "UNKNOWN" for item in rejected["findings"]),
            "Unknown channel validation was not carried into compatibility findings.")
        invalid = editor.call(batches, 422, key="s08-no-unknown", payload={**body, "dataset_id": unknown})
        unconfirmed = editor.call(batches, 422, key="s08-unconfirmed", payload={**body, "acknowledge_external_domain": False})
        require(invalid["code"] == "INFERENCE_INCOMPATIBLE" and unconfirmed["code"] == "EXTERNAL_DOMAIN_ACK_REQUIRED",
                "Inference returned incorrect rejection reasons for the two input gates.")
        editor.call(batches, 409, key="s08-inactive", payload={**body, "model_id": releases["dummy"][0]})
        foreign_asset = editor.call(f"{base}/assets", 201, key="s08-another-asset", payload={
            "identifier": "other-rig", "name": "Other rig", "profile_id": identities["profile"],
            "provenance": "user_declared",
        })["id"]
        editor.call(batches, 409, key="s08-wrong-asset", payload={**body, "asset_id": foreign_asset})
        editor.call(batches, 400, payload=body)
        batch, duplicate = race(lambda: editor.call(batches, 202, key="s08-batch", payload=body),
                                lambda: peer.call(batches, 202, key="s08-batch", payload=body))
        require(batch == duplicate, "Concurrent submissions did not share one job and batch.")
        viewer.call(batches, 403, key="s08-batch", payload=body)
        editor.call(batches, 403, key="s08-batch", payload=body, csrf=False)
        editor.call(batches, 409, key="s08-batch", payload={**body, "mode": "paced_replay"})
        work(store, once=True)
        assert_job(viewer, base, batch, "succeeded")
        original = check_predictions(viewer, base, batch["resource_id"], logistic[0], "logistic_score_contribution")
        verify_parity(original, references["logistic_regression"])
        verify_publication_transaction(store, tenant, batch, expected_joined=4)
        verify_prediction_constraints(store, tenant, original[0])
        outsider.call(f"{batches}/{batch['resource_id']}", 403)
        outsider.call(f"{other}/inference-batches/{batch['resource_id']}", 404)
        outsider.call(f"{other}/predictions/{original[0]['id']}", 404)
        outsider.call(f"{other}/predictions?batch_id={batch['resource_id']}", 404)
        require(not outsider.call(f"{other}/predictions", 200)["items"], "Foreign predictions leaked into an unfiltered list.")
        replay_body = {**body, "mode": "paced_replay", "replay_interval_ms": 1200}
        replay = editor.call(batches, 202, key="s08-replay", payload=replay_body)
        detail_path = f"{batches}/{replay['resource_id']}"
        forest = releases["random_forest"]
        publish_release(owner, base, asset, forest)
        stale = claim(store, tenant, "s08-interrupted-worker")
        require(stale and str(stale.job) == replay["job_id"], "Did not claim the queued replay.")
        with ThreadPoolExecutor(max_workers=1) as pool:
            attempt = pool.submit(run_inference, store, stale)
            wait_for(lambda: viewer.call(detail_path, 200)["prediction_count"] == 1,
                     "First paced prediction was never committed.", 20)
            with store.transaction() as conn:
                scope(conn, tenant)
                conn.execute("""
                    UPDATE job_runs SET lease_expires_at = clock_timestamp() - interval '1 second'
                    WHERE tenant_id = %s AND id = %s
                """, (tenant, stale.job))
            require(attempt.result(timeout=15) is False, "The expired worker was able to publish.")
        require(viewer.call(detail_path, 200)["prediction_count"] == 1, "The expired attempt appended another prediction.")
        work(store, once=True)
        progress = assert_job(viewer, base, replay, "succeeded")
        detail = viewer.call(detail_path, 200)
        require(progress["completed_items"] == progress["total_items"] == detail["prediction_count"] == 4
                and detail["deployment_id"] == deployment and detail["simulation"]
                and detail["replay_interval_ms"] == 1200 and detail["compatibility"] == compatible,
                "Replay failed to resume its original pinned batch or scope.")
        replay_rows = check_predictions(viewer, base, replay["resource_id"], logistic[0],
                                        "logistic_score_contribution", mode="paced_replay")
        verify_publication_transaction(store, tenant, replay, expected_joined=1)
        with store.transaction() as conn:
            scope(conn, tenant)
            updates = conn.execute("""
                SELECT payload->>'status' AS status FROM tenant_events
                WHERE tenant_id = %s AND topic = 'job.updated' AND payload->>'job_id' = %s ORDER BY id
            """, (tenant, replay["job_id"])).fetchall()
        require(updates[0]["status"] == "queued" and updates[-1]["status"] == "succeeded"
                and sum(item["status"] == "running" for item in updates) >= 4,
                "The replay did not persist its job events.")
        timestamps = [datetime.fromisoformat(row["created_at"]) for row in replay_rows]
        gaps = [(b - a).total_seconds() for a, b in zip(timestamps, timestamps[1:])]
        require(min(gaps) >= 1.2 and all((a["cycle_id"], a["probabilities"], a["explanation"]) ==
                                       (b["cycle_id"], b["probabilities"], b["explanation"])
                                       for a, b in zip(original, replay_rows, strict=True)),
                "Replay lost its cadence or prediction/explanation parity with batch serving.")
        candidate = editor.call(batches, 202, key="s08-forest", payload={**body, "model_id": forest[0]})
        work(store, once=True)
        assert_job(viewer, base, candidate, "succeeded")
        verify_parity(check_predictions(viewer, base, candidate["resource_id"], forest[0], "perturbation_sensitivity"),
                      references["random_forest"])
        cancelled = editor.call(batches, 202, key="s08-cancelled", payload={**replay_body, "model_id": forest[0]})
        cancelled_path = f"{batches}/{cancelled['resource_id']}"
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(work, store, once=True)
            wait_for(lambda: viewer.call(cancelled_path, 200)["prediction_count"] == 1,
                     "Cancellation fixture did not publish its first cycle.", 20)
            editor.call(f"{base}/jobs/{cancelled['job_id']}/cancel", 200, key="s08-cancel",
                        payload={"reason": "Stop the local replay verification."})
            running.result(timeout=15)
        require(assert_job(viewer, base, cancelled, "cancelled")["completed_items"] == 1
                and viewer.call(cancelled_path, 200)["prediction_count"] == 1,
                "Cancellation lost its partial progress or published after the checkpoint.")
        dummy = releases["dummy"]
        publish_release(owner, base, asset, dummy)
        baseline = editor.call(batches, 202, key="s08-dummy", payload={**body, "model_id": dummy[0]})
        work(store, once=True)
        assert_job(viewer, base, baseline, "succeeded")
        verify_parity(check_predictions(viewer, base, baseline["resource_id"], dummy[0], "majority_class_baseline"),
                      references["dummy"])
        synthetic = editor.call(batches, 202, key="s08-synthetic", payload={
            **body, "model_id": dummy[0], "dataset_id": simulation,
        })
        work(store, once=True)
        assert_job(viewer, base, synthetic, "succeeded")
        simulated = viewer.call(f"{batches}/{synthetic['resource_id']}", 200)
        simulated_rows = viewer.call(f"{base}/predictions?batch_id={synthetic['resource_id']}", 200)["items"]
        require(simulated["simulation"] and simulated["mode"] == "batch" and len(simulated_rows) == 4
                and simulated["compatibility"]["schema_compatible"] and not simulated["compatibility"]["validated_domain"]
                and all(row["simulation"] and "simulation only" in row["scope_warning"] for row in simulated_rows),
                "Synthetic input lost its simulation classification in batch serving.")
        with store.transaction() as conn:
            scope(conn, tenant)
            source = dataset_input(conn, tenant, UUID(target))
        artifact = store.archive_path(tenant, source["file_id"])
        damaged = editor.call(batches, 202, key="s08-damage", payload={**body, "model_id": dummy[0]})
        data = artifact.read_bytes()
        try:
            artifact.write_bytes(data + b" ")
            work(store, once=True)
            require(assert_job(viewer, base, damaged, "failed")["error_code"] == "SOURCE_HASH_MISMATCH"
                    and viewer.call(f"{batches}/{damaged['resource_id']}", 200)["prediction_count"] == 0,
                    "Archive integrity failure published predictions.")
        finally:
            artifact.write_bytes(data)
        require(all(item["dataset_id"] != unknown for item in viewer.call(batches, 200)["items"]),
                "Incompatible input was allowed to create an inference batch.")
        # Restore the fitted logistic release for the independent browser workflow.
        owner.call(f"{base}/assets/{asset}/rollback", 201, key="s08-restore", payload={
            "previous_deployment_id": deployment, "reason": "Verify logistic explanations in the browser.",
        })
    with serve(store) as url:
        viewer = Client(url)
        viewer.login("viewer@s04.example.com", identities["password"])
        require(viewer.call(detail_path, 200) == detail, "Replay changed across an API restart.")
    return {"target": target, "unknown": unknown, "asset": asset}, {
        "training_fixture_sha256": digest_file(folder / "training.zip"),
        "inference_fixture_sha256": digest_file(folder / "new-rig.zip"),
        "replay_publication_gaps_seconds": gaps, "replay_interval_ms": 1200, "cycled_predictions": len(original),
        "configurations": [item[2] for item in releases.values()],
        "platform": platform.platform(), "logical_cpus": os.cpu_count(), "worker_cpu_threads": 1,
        "packages": {name: version(name) for name in ("numpy", "scikit-learn", "psycopg")},
    }


def browser_test(store, inputs, password):
    stop = Event()

    def worker():
        while not stop.is_set():
            work(store, once=True)
            stop.wait(0.15)

    with serve(store, port=8103), ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(worker)
        try:
            result = subprocess.run([executable("node"), "frontend/tests/inference.integration.mjs"],
                                    input=json.dumps({**inputs, "password": password}).encode(),
                                    cwd=ROOT, timeout=80)
        finally:
            stop.set()
        running.result()
    require(result.returncode == 0, "The S08 Chromium workflow failed.")


def main(browser=False):
    migration, runtime = configured_logins()
    schema = f"sentinel_s08_{uuid4().hex}"
    sql(migration, rf"""
        BEGIN;
        CREATE SCHEMA "{schema}";
        SELECT format('GRANT USAGE ON SCHEMA %I TO %I', '{schema}', rolname)
        FROM pg_roles WHERE rolname = {literal(runtime.username)}
        \gexec
        COMMIT;
    """, "disposable S08 schema setup")
    try:
        require(migrate(migration, runtime, schema) == "created" and migrate(migration, runtime, schema) == "current",
                "The inference migration or its reapplication failed.")
        manager = Store(migration, schema)
        identities = seed(manager)
        tenant = UUID(identities["tenant"])
        with manager.transaction() as conn:
            seed_workspace(conn, email="owner@s08.example.com", password_hash=PasswordHasher().hash(identities["password"]),
                           name="Inference test", tenant=tenant)
            scope(conn, tenant)
            conn.execute("UPDATE sentinel_settings SET max_expanded_mb = 16 WHERE tenant_id = %s", (tenant,))
        (ROOT / ".cache").mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="s08-test-", dir=ROOT / ".cache") as scratch:
            folder = Path(scratch)
            store = Store(runtime, schema, folder / "artifacts")
            inputs, evidence = verify_http(store, identities, folder)
            if browser:
                browser_test(store, inputs, identities["password"])
        now = datetime.now(timezone.utc)
        evidence.update(recorded_at=now.isoformat(), browser_verified=browser,
                        scorer_sha256=digest_file(ROOT / "backend/app/inference_scoring.py"))
        target = ROOT / "logs" / f"s08-inference-{now:%Y%m%dT%H%M%S.%fZ}.json"
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        print("S08 passed persisted prediction identity, atomic completion, three-model serving parity, active-model "
              "pinning, paced recovery, cancellation, archive integrity, simulation, compatibility and tenant authorization.")
        print(f"S08 synthetic verification receipt: {target.relative_to(ROOT)}")
    finally:
        primary_failure = sys.exception()
        try:
            sql(migration, f'DROP SCHEMA "{schema}" CASCADE;', "disposable S08 schema cleanup")
        except PrerequisiteError as cleanup_failure:
            if primary_failure is None:
                raise
            print(cleanup_failure, file=sys.stderr)


if __name__ == "__main__":
    try:
        main("--browser" in sys.argv[1:])
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
