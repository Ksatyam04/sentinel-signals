"""Verify S07 through HTTP, leased subprocesses and an isolated native PostgreSQL schema."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import UUID, uuid4
from zipfile import ZipFile

from argon2 import PasswordHasher
from psycopg.errors import CheckViolation

from backend.app.database import configured_logins, literal, sql
from backend.app.development_worker import claim, publish
from backend.app.experiment_artifacts import read_artifact
from backend.app.experiment_store import split_input
from backend.app.features import EXTRACTOR_VERSION
from backend.app.migrate import migrate
from backend.app.seed import seed_workspace
from backend.app.store import Store
from backend.app.worker import scope, work
from backend.tests.experiment_integration import Client, assert_job, fixture, serve, upload
from backend.tests.validation_integration import require, seed
from data.fixtures.synthetic_archives import write_synthetic_zip
from scripts.runtime import ROOT, PrerequisiteError, executable


def race(first, second):
    started = Barrier(2)

    def invoke(call):
        started.wait(timeout=5)
        return call()

    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.submit(invoke, first), pool.submit(invoke, second)
        return left.result(), right.result()


def feature_and_split(store, api, base, dataset, name, seed_value, *, profile="low_memory_v1"):
    feature = api.call(f"{base}/datasets/{dataset}/features", 202, key=f"{name}-extract", payload={
        "extractor_version": EXTRACTOR_VERSION, "profile": profile,
    })
    work(store, once=True)
    assert_job(api, base, feature, "succeeded")
    split = api.call(f"{base}/split-protocols", 201, key=f"{name}-split", payload={
        "dataset_id": dataset, "seed": seed_value, "method": "cycle_stratified",
        "holdout_fraction": 0.2, "cv_folds": 3,
    })
    return feature["resource_id"], split["id"]


def verify_frozen_db(store, tenant, model):
    try:
        with store.transaction() as conn:
            scope(conn, tenant)
            conn.execute("UPDATE sentinel_models SET extractor_version = 'mutated' WHERE tenant_id = %s AND id = %s",
                         (tenant, model))
    except CheckViolation:
        return
    raise PrerequisiteError("Ordinary runtime credentials could rewrite frozen model lineage.")


def submit_confirmatory_race(owner, peer, path, body):
    def call(api, key):
        # The fixture client's status check raises a sanitized message on the losing 409 request.
        try:
            return api.call(path, 202, key=key, payload=body)
        except PrerequisiteError as error:
            if "409/HOLDOUT_ALREADY_EXPOSED" in str(error):
                return None
            raise

    results = race(lambda: call(owner, "s07-confirm-first"), lambda: call(peer, "s07-confirm-second"))
    require(sum(item is not None for item in results) == 1, "Exactly one final bundle must reserve the groups.")
    return next(item for item in results if item is not None)


def verify_http(store, migration, identities, folder):
    tenant = UUID(identities["tenant"])
    base = f"/api/v1/tenants/{tenant}"
    other_base = f"/api/v1/tenants/{identities['otherTenant']}"
    with serve(store) as url:
        owner, peer, editor, viewer, outside = [Client(url) for _ in range(5)]
        for client, email in [
            (owner, "registry@s07.example.com"), (peer, "peer@s07.example.com"),
            (editor, "editor@s04.example.com"), (viewer, "viewer@s04.example.com"),
            (outside, "owner@s04.example.com"),
        ]:
            client.login(email, identities["password"])
        path = fixture(folder / "original.zip")
        uploaded = upload(editor, tenant, identities["profile"], path, "s07")
        work(store, once=True)
        assert_job(viewer, base, uploaded, "succeeded")
        dataset = uploaded["resource_id"]
        data = viewer.call(f"{base}/datasets/{dataset}", 200)
        asset = data["asset_id"]
        require(data["provenance"] == "synthetic_demo", "A normal upload must preserve synthetic provenance.")
        feature_id, split_id = feature_and_split(store, editor, base, dataset, "s07-original", 447)

        # Exercise the trusted-provenance branch with invented samples. This administrative
        # fixture setup runs only in the disposable schema and cannot be called by the API.
        with migration.transaction() as conn:
            scope(conn, tenant)
            conn.execute("UPDATE sentinel_datasets SET provenance = 'reference_uci447' WHERE tenant_id = %s AND id = %s",
                         (tenant, dataset))
        training = editor.call(f"{base}/experiments", 202, key="s07-train", payload={
            "feature_set_id": feature_id, "split_protocol_id": split_id,
            "candidates": [{"algorithm": "dummy"}, {"algorithm": "logistic_regression"},
                           {"algorithm": "random_forest", "n_estimators": 10, "max_depth": 3}],
            "resource_budget": {"cpu_threads": 1, "max_seconds": 90, "max_candidates": 3},
        })
        work(store, once=True)
        assert_job(viewer, base, training, "succeeded")
        ids = viewer.call(f"{base}/experiments/{training['resource_id']}", 200)["candidate_model_ids"]
        dummy, logistic, forest = ids
        frozen_versions = []
        model_path = f"{base}/models/{logistic}"
        confirmed_path = f"{model_path}/evaluations"
        confirm = {"split_protocol_id": split_id, "scope": "confirmatory", "limitations": "",
                   "external_exposure": {"status": "none_declared", "notes": ""}, "baseline_model_ids": [dummy, forest]}
        owner.call(confirmed_path, 409, key="s07-unfrozen", payload=confirm)
        for model in ids:
            route = f"{base}/models/{model}/freeze"
            key = f"s07-freeze-{model}"
            body = {"expected_artifact_sha256": viewer.call(f"{base}/models/{model}", 200)["artifact_sha256"]}
            viewer.call(route, 403, key=key, payload=body)
            editor.call(route, 403, key=key, payload=body, csrf=False)
            editor.call(route, 409, key="s07-digest", payload={"expected_artifact_sha256": "0" * 64})
            frozen = editor.call(route, 200, key=key, payload=body)
            require(frozen["configuration_sha256"] and frozen["frozen_at"]
                    and frozen["training_source_sha256"] == data["source_sha256"]
                    and frozen == editor.call(route, 200, key=key, payload=body)
                    and frozen == editor.call(route, 200, key=f"{key}-again", payload=body),
                    "Freeze did not persist or was reapplied.")
            frozen_versions.append({key: frozen[key] for key in (
                "algorithm", "artifact_sha256", "configuration_sha256", "training_split_sha256")})
        verify_frozen_db(store, tenant, logistic)
        owner.call(confirmed_path, 409, key="s07-external", payload={
            **confirm, "external_exposure": {"status": "known", "notes": "The selector viewed outcomes externally."},
        })
        editor.call(confirmed_path, 403, key="s07-no-editor", payload=confirm)
        owner.call(confirmed_path, 400, payload=confirm)
        confirmed = submit_confirmatory_race(owner, peer, confirmed_path, confirm)
        evaluation_path = f"{base}/evaluations/{confirmed['resource_id']}"
        pending = viewer.call(evaluation_path, 200)
        require(pending["metrics"] is None and not pending["can_retry"]
                and all(item["metrics"] is None for item in pending["baseline_results"]),
                "Pending evaluation exposed a computed score.")
        outside.call(evaluation_path, 403)
        outside.call(f"{other_base}/evaluations/{confirmed['resource_id']}", 404)
        deploy_path, rollback_path = f"{base}/assets/{asset}/deployments", f"{base}/assets/{asset}/rollback"
        confirm_activation = {"model_id": logistic, "evaluation_id": confirmed["resource_id"],
                              "reason": "Activate the completed frozen candidate."}
        owner.call(deploy_path, 409, key="s07-pending", payload=confirm_activation)
        inspect = f"{base}/split-protocols/{split_id}/holdout/inspect"
        inspection_reason = {"reason": "Review source labels after the final evaluation."}
        owner.call(inspect, 409, key="s07-reserved", payload=inspection_reason)

        with store.transaction() as conn:
            scope(conn, tenant)
            split = split_input(conn, tenant, UUID(split_id))
        artifact = read_artifact(store, tenant, split["assignments_file_id"], split["assignment_sha256"], "json")
        original = artifact.read_bytes()
        artifact.write_bytes(original + b" ")
        try:
            work(store, once=True)
            failure = assert_job(viewer, base, confirmed, "failed")
            require(failure["error_code"] == "ARTIFACT_HASH_MISMATCH", "A modified assignment file was accepted.")
        finally:
            artifact.write_bytes(original)
        failed = viewer.call(evaluation_path, 200)
        require(failed["can_retry"] and failed["metrics"] is None, "The failed bundle cannot resume safely.")
        denied = owner.call(inspect, 409, key="s07-failed-inspection", payload=inspection_reason)
        require(denied["code"] == "HOLDOUT_RESERVED", "A retryable reservation disclosed held-out outcomes.")
        denied = owner.call(confirmed_path, 409, key="s07-failed-exploratory", payload={
            **confirm, "scope": "exploratory", "limitations": "Probe a retryable reservation with exploratory scoring.",
        })
        require(denied["code"] == "HOLDOUT_RESERVED", "Exploratory scoring bypassed a retryable reservation.")
        owner.call(confirmed_path, 409, key="s07-no-new-final", payload=confirm)
        retry = owner.call(f"{evaluation_path}/retry", 202, key="s07-retry",
                           payload={"reason": "Restore the original assignment artifact."})
        require(retry == confirmed, "Retry created a new logical evaluation or job.")
        stale = claim(store, tenant, "s07-expired-evaluation")
        require(stale and str(stale.job) == confirmed["job_id"], "Retry did not target the reserved job.")
        with store.transaction() as conn:
            scope(conn, tenant)
            conn.execute("UPDATE job_runs SET lease_expires_at = clock_timestamp() - interval '1s' WHERE id = %s",
                         (stale.job,))
        require(not publish(store, stale, error="S07_STALE_LEASE"), "An expired release worker published.")
        work(store, once=True)
        job = assert_job(viewer, base, confirmed, "succeeded")
        measured = viewer.call(evaluation_path, 200)
        require(job["completed_items"] == job["total_items"] == 3 and measured["metrics"]["cycle_count"] == 3
                and not measured["can_retry"]
                and [row["support"] for row in measured["metrics"]["class_metrics"]] == [1, 1, 1]
                and measured["evaluation_bundle_sha256"] == pending["evaluation_bundle_sha256"]
                and [item["model_id"] for item in measured["baseline_results"]] == [dummy, forest]
                and all(item["metrics"]["cycle_count"] == 3 for item in measured["baseline_results"]),
                "The completed worker did not score the pinned bundle and both baselines on the same holdout.")
        require(viewer.call(confirmed_path, 200)["items"] == [measured], "Registry list does not show evaluation.")
        owner.call(f"{evaluation_path}/retry", 409, key="s07-retry-completed", payload=inspection_reason)
        viewer.call(inspect, 403, key="s07-inspect", payload=inspection_reason)
        inspected = owner.call(inspect, 200, key="s07-inspect", payload=inspection_reason)
        require(inspected["holdout_state"] == "consumed" and len(inspected["labels"]) == 3,
                "Inspection did not consume the holdout and return its source outcomes.")

        # The ZIP digest, original row numbers, dataset and split IDs, and seed all change.
        with ZipFile(path) as archive:
            members = {name: "\n".join(reversed(archive.read(name).decode().splitlines())) + "\n"
                       for name in archive.namelist()}
        copy = upload(editor, tenant, identities["profile"], write_synthetic_zip(folder / "copy.zip", members),
                      "s07-repacked")
        work(store, once=True)
        assert_job(viewer, base, copy, "succeeded")
        copy_info = viewer.call(f"{base}/datasets/{copy['resource_id']}", 200)
        require(copy_info["source_sha256"] != data["source_sha256"], "The fixture did not actually repack the samples.")
        _, copy_split = feature_and_split(store, editor, base, copy["resource_id"], "s07-copy", 448)
        rejection = owner.call(confirmed_path, 409, key="s07-copied-holdout",
                               payload={**confirm, "split_protocol_id": copy_split})
        require(rejection["code"] == "HOLDOUT_ALREADY_EXPOSED", "A repacked and reseeded source cleared exposure.")
        exploratory = owner.call(f"{base}/models/{dummy}/evaluations", 202, key="s07-exploratory", payload={
            **confirm, "split_protocol_id": copy_split, "scope": "exploratory", "baseline_model_ids": [],
            "limitations": "Repacked synthetic cycles exercise the consumed-holdout boundary.",
            "external_exposure": {"status": "uncertain", "notes": "These cycles were used by the fixture selector."},
        })
        work(store, once=True)
        assert_job(viewer, base, exploratory, "succeeded")
        exploratory_eval = viewer.call(f"{base}/evaluations/{exploratory['resource_id']}", 200)
        require(exploratory_eval["scope"] == "exploratory" and exploratory_eval["warning"]
                and exploratory_eval["external_exposure"]["status"] == "uncertain",
                "Exploratory scope and the owner's declaration must survive publication.")
        exploratory_activation = {"model_id": dummy, "evaluation_id": exploratory["resource_id"],
                                  "reason": "Activate an evaluated diagnostic demonstration."}
        editor.call(deploy_path, 403, key="s07-promote", payload=confirm_activation)
        owner.call(deploy_path, 403, key="s07-promote", payload=confirm_activation, csrf=False)
        owner.call(deploy_path, 409, key="s07-unmatched-evaluation",
                   payload={**confirm_activation, "evaluation_id": exploratory["resource_id"]})
        first, second = race(
            lambda: owner.call(deploy_path, 201, key="s07-promote", payload=confirm_activation),
            lambda: peer.call(deploy_path, 201, key="s07-promote-other", payload=exploratory_activation),
        )
        require(first["id"] != second["id"] and second["warning"], "Concurrent promotions did not preserve both records.")
        # Force viewer pagination to exercise the actual cursor contract.
        page = viewer.call(f"{deploy_path}?limit=1", 200)
        history = page["items"] + viewer.call(f"{deploy_path}?cursor={page['next_cursor']}", 200)["items"]
        active = [item for item in history if item["retired_at"] is None]
        retired = [item for item in history if item["retired_at"] is not None]
        require(len(active) == len(retired) == 1 and active[0]["previous_deployment_id"] == retired[0]["id"],
                "The HTTP history did not contain exactly one current deployment and its predecessor.")
        with store.transaction() as conn:
            scope(conn, tenant)
            count = conn.execute("""
                SELECT count(*) AS active FROM sentinel_deployments
                WHERE tenant_id = %s AND asset_id = %s AND retired_at IS NULL
            """, (tenant, asset)).fetchone()["active"]
            require(count == 1, "The physical database did not contain exactly one current deployment.")
        viewer.call(deploy_path, 403, key="s07-promote", payload=confirm_activation)
        outside.call(deploy_path, 403)
        outside.call(f"{other_base}/assets/{asset}/deployments", 404)
        require(owner.call(deploy_path, 201, key="s07-promote", payload=confirm_activation) == first,
                "Replaying a concurrent promotion must return its original receipt.")
        require(first["activated_by"] != second["activated_by"], "The concurrency test must use distinct owners.")
        with migration.transaction() as conn:
            scope(conn, tenant)
            conn.execute("UPDATE memberships SET role = 'editor' WHERE tenant_id = %s AND user_id = %s",
                         (tenant, second["activated_by"]))
        peer.call(deploy_path, 403, key="s07-promote-other", payload=exploratory_activation)
        back = {"previous_deployment_id": retired[0]["id"], "reason": "Restore this asset's original release."}
        owner.call(f"{base}/assets/{copy_info['asset_id']}/rollback", 404, key="s07-wrong-asset", payload=back)
        editor.call(rollback_path, 403, key="s07-rollback", payload=back)
        rolled = owner.call(rollback_path, 201, key="s07-rollback", payload=back)
        require(rolled == owner.call(rollback_path, 201, key="s07-rollback", payload=back),
                "Rollback replay created another activation.")
        final_rows = viewer.call(deploy_path, 200)["items"]
        require(len(final_rows) == 3 and sum(item["retired_at"] is None for item in final_rows) == 1
                and rolled["previous_deployment_id"] == active[0]["id"]
                and rolled["rollback_target_id"] == retired[0]["id"]
                and (rolled["model_id"], rolled["evaluation_id"]) == (retired[0]["model_id"], retired[0]["evaluation_id"]),
                "Rollback did not append an activation using the exact historical model and evaluation.")
        owner.call(confirmed_path, 409, key="s07-confirm-after-rollback", payload=confirm)
        with store.transaction() as conn:
            scope(conn, tenant)
            reservations = conn.execute("""
                SELECT count(*) AS count, count(DISTINCT job_id) AS jobs FROM sentinel_evaluation_exposures
                WHERE tenant_id = %s AND exposure_kind = 'final'
            """, (tenant,)).fetchone()
            require(reservations == {"count": 3, "jobs": 1}, "Final reservations were lost or duplicated.")
            actions = conn.execute("""
                SELECT action, count(*) AS count FROM audit_events WHERE tenant_id = %s AND resource_kind = 'deployment'
                GROUP BY action ORDER BY action
            """, (tenant,)).fetchall()
            require(actions == [{"action": "promote", "count": 2}, {"action": "rollback", "count": 1}],
                    "Registry history does not match its audit trail.")
    with serve(store) as url:
        reader = Client(url)
        reader.login("viewer@s04.example.com", identities["password"])
        require(reader.call(deploy_path, 200)["items"] == final_rows and reader.call(evaluation_path, 200) == measured,
                "Registry history and measured results did not survive API restart.")
    by_model = dict(zip(ids, ("dummy", "logistic_regression", "random_forest"), strict=True))
    evaluations = []
    for result in (measured, exploratory_eval):
        evaluations.append({
            "algorithm": by_model[result["model_id"]], "scope": result["scope"],
            "bundle_sha256": result["evaluation_bundle_sha256"], "metrics": result["metrics"],
            "baselines": [{"algorithm": by_model[item["model_id"]], "metrics": item["metrics"]}
                          for item in result["baseline_results"]],
            "runtime": result["runtime"],
        })
    evidence = {
        "fixture": "Generated synthetic hydraulic cycles. Test-only trusted-provenance branch.",
        "source_sha256": data["source_sha256"], "repacked_source_sha256": copy_info["source_sha256"],
        "frozen_versions": frozen_versions, "evaluations": evaluations,
        "active_after_race": count, "activations_after_rollback": len(final_rows),
        "final_reservation_counts": reservations,
    }
    return {"asset": asset, "model": dummy}, evidence


def verify_browser(store, identities, saved):
    with serve(store, port=8103):
        result = subprocess.run([executable("node"), "frontend/tests/registry.integration.mjs"],
                                input=json.dumps({**saved, "password": identities["password"]}).encode(),
                                cwd=ROOT, timeout=70)
    require(result.returncode == 0, "The S07 Chromium registry workflow failed.")


def main(browser=False):
    if browser:
        require((ROOT / "dist" / "index.html").is_file(), "Build the frontend before running S07 browser checks.")
    migration, runtime = configured_logins()
    schema = f"sentinel_s07_{uuid4().hex}"
    sql(migration, rf"""
        BEGIN;
        CREATE SCHEMA "{schema}";
        SELECT format('GRANT USAGE ON SCHEMA %I TO %I', '{schema}', rolname)
        FROM pg_roles WHERE rolname = {literal(runtime.username)}
        \gexec
        COMMIT;
    """, "disposable S07 schema setup")
    try:
        require(migrate(migration, runtime, schema) == "created" and migrate(migration, runtime, schema) == "current",
                "The registry migration or its reapplication failed.")
        manager = Store(migration, schema)
        identities = seed(manager)
        tenant = UUID(identities["tenant"])
        with manager.transaction() as conn:
            for email in ("registry@s07.example.com", "peer@s07.example.com"):
                seed_workspace(conn, email=email, password_hash=PasswordHasher().hash(identities["password"]),
                               name="Registry fixture", tenant=tenant)
            scope(conn, tenant)
            conn.execute("UPDATE sentinel_settings SET max_expanded_mb = 16 WHERE tenant_id = %s", (tenant,))
        (ROOT / ".cache").mkdir(exist_ok=True)
        with TemporaryDirectory(dir=ROOT / ".cache", prefix="s07-test-") as scratch:
            folder = Path(scratch)
            store = Store(runtime, schema, folder / "artifacts")
            saved, evidence = verify_http(store, manager, identities, folder)
            if browser:
                verify_browser(store, identities, saved)
        recorded_at = datetime.now(timezone.utc)
        evidence.update(recorded_at=recorded_at.isoformat(), browser_verified=browser)
        target = ROOT / "logs" / f"s07-registry-{recorded_at:%Y%m%dT%H%M%S.%fZ}.json"
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        print("S07 passed two concurrent owner promotions, one active database row and a three-activation rollback history.")
        print("S07 passed one-time final reservation, same-job retry, stale-lease fencing, inspection and repacked/reseeded rejection.")
        print("S07 passed role, tenant, CSRF, audited replay and API restart checks with synthetic fixtures.")
        print(f"S07 synthetic verification receipt: {target.relative_to(ROOT)}")
    finally:
        sql(migration, f'DROP SCHEMA "{schema}" CASCADE;', "disposable S07 schema cleanup")


if __name__ == "__main__":
    try:
        main("--browser" in sys.argv[1:])
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
