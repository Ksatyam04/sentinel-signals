"""Exercise S06 over live HTTP and the worker using disposable PostgreSQL state."""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
from random import Random
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import UUID, uuid4

import numpy as np
from psycopg.types.json import Jsonb

from backend.app.api import build_app
from backend.app.archives import MATRIX_FORMAT
from backend.app.compatibility import STARTING_PROFILE
from backend.app.database import configured_logins, literal, sql
from backend.app.development_worker import SOURCE_FAMILY, claim, publish
from backend.app.experiment_artifacts import digest_file, read_artifact
from backend.app.experiment_inputs import project_development, read_features
from backend.app.experiment_store import dataset_input, feature_input, label_source, split_input
from backend.app.features import EXTRACTOR_VERSION
from backend.app.migrate import migrate
from backend.app.serve import local_server
from backend.app.store import API_ORIGIN, Store
from backend.app.worker import scope, work
from backend.tests.validation_integration import require, seed, wait_for
from data.fixtures.synthetic_archives import write_synthetic_zip
from scripts.runtime import ROOT, PrerequisiteError


def fixture(path, *, cycle_count=18, seed=447, channels=STARTING_PROFILE.channels):
    random = Random(seed)
    labels = [index % 3 for index in range(cycle_count)]
    offsets = [0.45 * label + random.uniform(-0.6, 0.6) for label in labels]
    members = {"profile.txt": "".join(f"100\t100\t{label}\t130\t0\n" for label in labels)}
    for position, channel in enumerate(channels, 1):
        members[f"{channel.sensor_id}.txt"] = "".join(
            "\t".join(f"{position + offset + random.uniform(-0.9, 0.9):.3f}"
                      for _ in range(channel.samples_per_cycle)) + "\n" for offset in offsets
        )
    return write_synthetic_zip(path, members)


class Client:
    def __init__(self, url):
        self.url = url
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self.csrf = None

    def call(self, path, status, *, payload=None, key=None, csrf=True, content_type="application/json"):
        headers = {"Origin": API_ORIGIN}
        if payload is not None:
            headers["Content-Type"] = content_type
        if csrf and self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        if key:
            headers["Idempotency-Key"] = key
        if payload is not None and not isinstance(payload, bytes):
            payload = json.dumps(payload).encode()
        try:
            response = self.opener.open(Request(self.url + path, data=payload, headers=headers), timeout=20)
        except HTTPError as error:
            response = error
        with response:
            body = json.load(response)
            code = body.get("code", "none")
            require(response.code == status,
                    f"HTTP {path.split('/')[-1] or '/'} returned {response.code}/{code}, expected {status}.")
            return body

    def login(self, email, password):
        self.csrf = self.call("/api/v1/auth/csrf", 200)["csrf_token"]
        self.call("/api/v1/auth/login", 200, payload={"email": email, "password": password})
        self.csrf = self.call("/api/v1/auth/csrf", 200)["csrf_token"]


@contextmanager
def serve(store, port=0):
    with socket.socket() as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", port))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = local_server(build_app(store))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            wait_for(lambda: server.started, "S06 API did not become ready.")
            yield url
        finally:
            server.should_exit = True
            thread.join(10)


def upload(client, tenant, profile, path, tag="s06", *, asset_id=None, archive_format=MATRIX_FORMAT):
    base = f"/api/v1/tenants/{tenant}"
    if asset_id is None:
        asset_id = client.call(f"{base}/assets", 201, key=f"{tag}-create-asset", payload={
            "identifier": f"{tag}-synthetic-rig", "name": f"Synthetic {tag.upper()} rig", "profile_id": profile,
            "provenance": "synthetic_demo",
        })["id"]
    fields = {"asset_id": asset_id, "profile_id": profile,
              "name": f"Generated {tag.upper()} cycles", "format": archive_format}
    boundary = uuid4().hex
    form = b"".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        for key, value in fields.items()
    )
    form += (f'--{boundary}\r\nContent-Disposition: form-data; name="archive"; filename="fixture.zip"\r\n'
             f'Content-Type: application/zip\r\n\r\n'.encode() + path.read_bytes()
             + f"\r\n--{boundary}--\r\n".encode())
    return client.call(f"{base}/datasets", 202, key=f"{tag}-upload-zip", payload=form,
                       content_type=f"multipart/form-data; boundary={boundary}")


def assert_job(client, base, receipt, status):
    job = client.call(f"{base}/jobs/{receipt['job_id']}", 200)
    require(job["status"] == status,
            f"Job {job['kind']} reached {job['status']}/{job['error_code']} with "
            f"{job['completed_items']}/{job['total_items']} steps, expected {status}.")
    return job


def verify_results(store, tenant, dataset_id, feature_id, split_id, receipt, result):
    report = result["development_report"]
    require(report["usage"]["fits"] == 12 and report["usage"]["wall_seconds"] > 0
            and report["usage"]["cpu_seconds"] > 0 and report["usage"]["peak_memory_mb"] > 0
            and report["budget"] == {"cpu_threads": 2, "max_seconds": 90, "max_candidates": 3,
                                     "effective_max_seconds": 90},
            "The fit did not record actual resource use and the effective budget.")
    require(report["runtime"]["native_threadpools"] and
            all(pool["num_threads"] <= 2 for pool in report["runtime"]["native_threadpools"]),
            "A native threadpool exceeded its declared cap.")
    with store.transaction() as conn:
        scope(conn, tenant)
        dataset = dataset_input(conn, tenant, dataset_id)
        feature = feature_input(conn, tenant, feature_id)
        split = split_input(conn, tenant, split_id)
        source = label_source(conn, tenant, dataset)
        models = conn.execute("""
            SELECT m.*, f.sha256, f.size_bytes FROM sentinel_models m
            JOIN stored_files f ON (f.tenant_id, f.id) = (m.tenant_id, m.artifact_file_id)
            WHERE m.tenant_id = %s AND m.experiment_id = %s
        """, (tenant, UUID(receipt["resource_id"]))).fetchall()
        exposure = conn.execute("""
            SELECT exposure_kind, canonical_group_sha256 FROM sentinel_evaluation_exposures WHERE tenant_id = %s
        """, (tenant,)).fetchall()
        require(conn.execute("SELECT count(*) AS n FROM sentinel_evaluations").fetchone()["n"] == 0,
                "S06 unexpectedly created a release evaluation.")
        events = conn.execute("""
            SELECT payload->>'status' AS status FROM tenant_events
            WHERE tenant_id = %s AND topic = 'job.updated' AND payload->>'job_id' = %s ORDER BY id
        """, (tenant, receipt["job_id"])).fetchall()
        require([row["status"] for row in events][0] == "queued"
                and [row["status"] for row in events].count("running") >= 2
                and [row["status"] for row in events][-1] == "succeeded", "Persisted job events are incomplete.")
    batch = read_features(store, tenant, feature)
    manifest, development = project_development(store, tenant, split, source, batch)
    groups = {item.canonical_group_sha256 for item in manifest.assignments if item.validation_fold is not None}
    holdout = {item.cycle_key for item in manifest.assignments if item.validation_fold is None}
    require(len(development) == 15 and len(holdout) == 3 and split["holdout_state"] == "sealed"
            and len(exposure) == 15 and {row["exposure_kind"] for row in exposure} == {"development"}
            and {row["canonical_group_sha256"] for row in exposure} == groups,
            "Exposure history or the final split boundary is incorrect.")
    require(len(batch.columns) == 60 and len(models) == 3 and
            set(result["candidate_model_ids"]) == {str(model["id"]) for model in models},
            "Feature and candidate artifacts are incomplete.")
    require(report["lineage"]["split_sha256"] == manifest.assignment_sha256
            and report["lineage"]["feature_sha256"] == feature["file_sha256"]
            and report["lineage"]["source_sha256"] == dataset["source_sha256"],
            "Source, feature and split lineage did not match.")

    for candidate in report["candidates"]:
        algorithm = candidate["configuration"]["algorithm"]
        model = next(item for item in models if item["algorithm"] == algorithm)
        path = read_artifact(store, tenant, model["artifact_file_id"], model["artifact_sha256"], "json")
        bundle = json.loads(path.read_bytes())
        require(model["artifact_sha256"] == model["sha256"] == digest_file(path)
                and model["size_bytes"] == path.stat().st_size and model["validation_scope"] == "synthetic_only"
                and model["frozen_at"] is None and model["required_channels"] ==
                [asdict(channel) for channel in STARTING_PROFILE.channels]
                and bundle["classes"] == [0, 1, 2] and bundle["configuration"] == candidate["configuration"]
                and bundle["lineage"] == report["lineage"]
                and model["development_metrics"] == candidate["metrics"],
                "A candidate artifact, relational row or model card did not match.")
        matrix = candidate["metrics"]["confusion_matrix"]
        require([sum(row) for row in matrix] == [5, 5, 5]
                and sum(sum(row) for row in matrix) - sum(matrix[i][i] for i in range(3)) == len(candidate["mistakes"])
                and len(candidate["folds"]) == 3 and all(item["cycle"] not in holdout for item in candidate["mistakes"]),
                "The reported mistakes, fold support or confusion matrix are inconsistent.")
        if algorithm == "logistic_regression":
            development_mean = np.mean([row["features"] for row in development], axis=0)
            full_mean = np.mean([row.predictors for row in batch.rows], axis=0)
            require(np.allclose(bundle["state"]["mean"], development_mean)
                    and not np.allclose(bundle["state"]["mean"], full_mean),
                    "The persisted scaler has learned from outside the development partition.")
        elif algorithm == "random_forest":
            require(len(bundle["state"]["trees"]) == 24, "The artifact does not contain the requested trained forest.")
        else:
            require(np.allclose(bundle["state"]["class_prior"], [1 / 3] * 3),
                    "The dummy artifact does not contain the observed development priors.")
    return {
        "fixture_sha256": dataset["source_sha256"], "feature_sha256": feature["file_sha256"],
        "split_sha256": manifest.assignment_sha256, "development_cycles": len(development),
        "sealed_cycles": len(holdout), "fits": report["usage"]["fits"], "budget": report["budget"],
        "usage": report["usage"], "runtime": report["runtime"],
        "candidate_artifact_sha256": {model["algorithm"]: model["artifact_sha256"] for model in models},
        "metrics": [{"algorithm": item["configuration"]["algorithm"],
                     "configuration": item["configuration"],
                     **{key: item["metrics"][key] for key in (
                         "macro_f1", "balanced_accuracy", "confusion_matrix", "latency_ms_p95")}}
                    for item in report["candidates"]],
    }


def verify_http(store, identities, folder):
    tenant = UUID(identities["tenant"])
    base = f"/api/v1/tenants/{tenant}"
    other_base = f"/api/v1/tenants/{identities['otherTenant']}"
    features = {"extractor_version": EXTRACTOR_VERSION, "profile": "low_memory_v1"}
    with serve(store) as url:
        editor, viewer, outside = Client(url), Client(url), Client(url)
        editor.login("editor@s04.example.com", identities["password"])
        viewer.login("viewer@s04.example.com", identities["password"])
        outside.login("owner@s04.example.com", identities["password"])
        uploaded = upload(editor, tenant, identities["profile"], fixture(folder / "fixture.zip"))
        dataset = uploaded["resource_id"]
        extract = f"{base}/datasets/{dataset}/features"
        editor.call(extract, 409, payload=features, key="s06-not-yet-valid")
        work(store, once=True)
        assert_job(editor, base, uploaded, "succeeded")
        viewer.call(extract, 403, payload=features, key="s06-extract")
        outside.call(extract, 403, payload=features, key="s06-extract")
        editor.call(extract, 403, payload=features, key="s06-extract", csrf=False)
        editor.call(extract, 400, payload=features)
        feature = editor.call(extract, 202, payload=features, key="s06-extract")
        require(editor.call(extract, 202, payload=features, key="s06-extract") == feature, "Feature replay changed.")
        work(store, once=True)
        assert_job(editor, base, feature, "succeeded")
        feature_id = feature["resource_id"]

        splits = f"{base}/split-protocols"
        split_body = {"dataset_id": dataset, "method": "cycle_stratified", "seed": 447,
                      "holdout_fraction": 0.2, "cv_folds": 3}
        split = editor.call(splits, 201, key="s06-split", payload=split_body)
        require(editor.call(splits, 201, key="s06-split", payload=split_body) == split
                and split["feature_set_id"] == feature_id and split["holdout_state"] == "sealed",
                "The split did not stay bound to the feature set.")
        experiments = f"{base}/experiments"
        body = {"feature_set_id": feature_id, "split_protocol_id": split["id"], "candidates": [
            {"algorithm": "dummy"}, {"algorithm": "logistic_regression", "regularization_c": 1},
            {"algorithm": "random_forest", "n_estimators": 24, "max_depth": 4},
        ], "resource_budget": {"cpu_threads": 2, "max_seconds": 90, "max_candidates": 3}}
        editor.call(experiments, 422, key="s06-too-many-threads", payload={
            **body, "resource_budget": {**body["resource_budget"], "cpu_threads": 3},
        })
        editor.call(experiments, 422, key="s06-repeated-config", payload={
            **body, "candidates": [{"algorithm": "dummy"}, {"algorithm": "dummy"}],
        })
        outside.call(f"{other_base}/experiments", 404, key="s06-cross-tenant", payload=body)
        train = editor.call(experiments, 202, key="s06-train", payload=body)
        require(editor.call(experiments, 202, key="s06-train", payload=body) == train, "Experiment replay changed.")
        editor.call(experiments, 409, key="s06-train", payload={**body, "candidates": body["candidates"][:2]})
        viewer.call(experiments, 403, key="s06-train", payload=body)
        editor.call(experiments, 403, key="s06-train", payload=body, csrf=False)

        stale = claim(store, tenant, "s06-expired-attempt")
        require(stale and str(stale.job) == train["job_id"], "The development experiment was not queued.")
        with store.transaction() as conn:
            scope(conn, tenant)
            conn.execute("UPDATE job_runs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id = %s",
                         (stale.job,))
        require(not publish(store, stale, error="TEST_STALE_LEASE"), "An expired development lease could publish.")
        work(store, once=True)
        completed = assert_job(editor, base, train, "succeeded")
        require(completed["completed_items"] == completed["total_items"] == 12, "Fit progress is inaccurate.")
        experiment_path = f"{experiments}/{train['resource_id']}"
        result = viewer.call(experiment_path, 200)
        model = result["candidate_model_ids"][0]
        outside.call(experiment_path, 403)
        outside.call(f"{other_base}/experiments/{train['resource_id']}", 404)
        outside.call(f"{other_base}/models/{model}", 404)
        outside.call(f"{other_base}/feature-sets/{feature_id}", 404)
        require(outside.call(f"{other_base}/models", 200)["items"] == [], "Candidate list crossed workspaces.")
        require(viewer.call(f"{base}/models/{model}", 200)["validation_scope"] == "synthetic_only",
                "A synthetic candidate got an invalid scope.")
        retained = verify_results(store, tenant, UUID(dataset), UUID(feature_id), UUID(split["id"]), train, result)

        cancelled = editor.call(experiments, 202, key="s06-cancel-test", payload=body)
        editor.call(f"{base}/jobs/{cancelled['job_id']}/cancel", 200, key="s06-cancel-request", payload={"reason": ""})
        work(store, once=True)
        assert_job(editor, base, cancelled, "cancelled")
        require(viewer.call(f"{experiments}/{cancelled['resource_id']}", 200)["candidate_model_ids"] == [],
                "A cancelled job published a model.")

        # An altered assignment artifact must fail before any fit or result publication.
        damaged = editor.call(experiments, 202, key="s06-integrity-test", payload=body)
        with store.transaction() as conn:
            scope(conn, tenant)
            info = split_input(conn, tenant, UUID(split["id"]))
        path = read_artifact(store, tenant, info["assignments_file_id"], info["assignment_sha256"], "json")
        original = path.read_bytes()
        require(sha256(original).hexdigest() == info["assignment_sha256"], "Split bytes changed unexpectedly.")
        path.write_bytes(original + b" ")
        try:
            work(store, once=True)
            require(assert_job(editor, base, damaged, "failed")["error_code"] == "ARTIFACT_HASH_MISMATCH",
                    "A tampered split was not rejected.")
        finally:
            path.write_bytes(original)

        # Stand in for an existing final reservation made by the future release path.
        protected = editor.call(experiments, 202, key="s06-protected-group", payload=body)
        with store.transaction() as conn:
            scope(conn, tenant)
            existing = conn.execute("""
                SELECT canonical_group_sha256, recorded_by FROM sentinel_evaluation_exposures
                WHERE tenant_id = %s AND job_id = %s ORDER BY canonical_group_sha256 LIMIT 1
            """, (tenant, UUID(train["job_id"]))).fetchone()
            conn.execute("""
                INSERT INTO sentinel_evaluation_exposures (tenant_id, source_family_key, canonical_group_sha256,
                    exposure_kind, job_id, recorded_by, evaluation_bundle_sha256, provenance)
                VALUES (%s, %s, %s, 'final', %s, %s, %s, %s)
            """, (tenant, SOURCE_FAMILY, existing["canonical_group_sha256"], UUID(train["job_id"]),
                  existing["recorded_by"], sha256(b"synthetic prior bundle").hexdigest(), Jsonb({"test": True})))
        work(store, once=True)
        require(assert_job(editor, base, protected, "failed")["error_code"] == "FINAL_GROUP_IN_DEVELOPMENT"
                and viewer.call(f"{experiments}/{protected['resource_id']}", 200)["candidate_model_ids"] == [],
                "The job could train a reserved final group.")
    with serve(store) as url:
        reader = Client(url)
        reader.login("viewer@s04.example.com", identities["password"])
        require(reader.call(experiment_path, 200) == result, "Experiment report did not survive API restart.")
    return retained


def main():
    migration, runtime = configured_logins()
    schema = f"sentinel_s06_{uuid4().hex}"
    sql(migration, rf"""
        BEGIN;
        CREATE SCHEMA "{schema}";
        SELECT format('GRANT USAGE ON SCHEMA %I TO %I', '{schema}', rolname)
        FROM pg_roles WHERE rolname = {literal(runtime.username)}
        \gexec
        COMMIT;
    """, "disposable S06 schema setup")
    try:
        migrate(migration, runtime, schema)
        (ROOT / ".cache").mkdir(exist_ok=True)
        with TemporaryDirectory(dir=ROOT / ".cache", prefix="s06-test-") as scratch:
            folder = Path(scratch)
            identities = seed(Store(migration, schema))
            store = Store(runtime, schema, folder / "artifacts")
            with store.transaction() as conn:
                scope(conn, UUID(identities["tenant"]))
                conn.execute("UPDATE sentinel_settings SET max_expanded_mb = 16 WHERE tenant_id = %s",
                             (UUID(identities["tenant"]),))
            retained = verify_http(store, identities, folder)
        recorded_at = datetime.now(timezone.utc)
        retained["recorded_at"] = recorded_at.isoformat()
        target = ROOT / "logs" / f"s06-development-{recorded_at:%Y%m%dT%H%M%S.%fZ}.json"
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(retained, indent=2) + "\n", encoding="utf-8")
        print("S06 passed HTTP authorization, replay, split integrity, prior final reservation, lease recovery, "
              "cancellation and API restart.")
        print(f"S06 fitted 3 candidates across 3 folds plus development refits. "
              f"Verified 15 development cycles, 3 sealed cycles and 3 hashed model artifacts. Receipt: {target.relative_to(ROOT)}")
    finally:
        sql(migration, f'DROP SCHEMA "{schema}" CASCADE;', "disposable S06 schema cleanup")


if __name__ == "__main__":
    try:
        main()
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
