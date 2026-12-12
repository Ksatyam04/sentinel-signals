"""Verify S09 review transitions on native PostgreSQL with synthetic predictions."""

from concurrent.futures import ThreadPoolExecutor
from secrets import token_urlsafe
import json
import subprocess
import sys
from threading import Barrier
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from psycopg.errors import CheckViolation, ForeignKeyViolation

from backend.app.database import configured_logins, literal, sql
from backend.app.migrate import migrate, schema_path
from backend.app.store import Store
from backend.app.worker import scope
from backend.tests.database_integration import SQL_FIXTURES
from backend.tests.experiment_integration import Client, serve
from backend.tests.validation_integration import require
from scripts.runtime import ROOT, PrerequisiteError, executable


TENANT = UUID("20000000-0000-0000-0000-000000000001")
OTHER = UUID("20000000-0000-0000-0000-000000000002")
OWNER = UUID("10000000-0000-0000-0000-000000000001")
EDITOR = UUID("10000000-0000-0000-0000-000000000002")
BASE = f"/api/v1/tenants/{TENANT}"


def seed_predictions(manager, password):
    with manager.transaction() as conn:
        scope(conn, TENANT)
        conn.execute("UPDATE users SET password_hash = %s WHERE id IN (%s, %s, %s)",
                     (PasswordHasher().hash(password), OWNER, EDITOR,
                      UUID("10000000-0000-0000-0000-000000000003")))
        predictions = {}
        # These rows share a transaction timestamp. Fix their tie-break order so
        # acknowledging the HTTP fixture always leaves more unread rows to page to.
        for index, name in enumerate(("HTTP review", "Browser review", "Unread boundary"), start=1):
            cycle = conn.execute("""
                INSERT INTO sentinel_cycles (tenant_id, dataset_id, source_cycle_key, raw_locator,
                    validation_status, reference_target)
                VALUES (%s, %s, %s, '{}', 'valid', 2) RETURNING id
            """, (TENANT, TENANT, name)).fetchone()["id"]
            predictions[name] = conn.execute("""
                INSERT INTO sentinel_predictions (id, tenant_id, batch_id, dataset_id, cycle_id, predicted_class,
                    probabilities, explanation)
                VALUES (%s, %s, %s, %s, %s, 0, '[1,0,0]',
                    jsonb_build_object('method', 'majority_class_baseline', 'method_version', '1',
                        'model_id', %s::text, 'predicted_class', 0, 'features', '[]'::jsonb,
                        'limitations', jsonb_build_array('Synthetic prediction fixture.')))
                RETURNING id
            """, (UUID(int=index), TENANT, TENANT, TENANT, cycle, str(TENANT))).fetchone()["id"]
        batch = conn.execute("""
            INSERT INTO sentinel_inference_batches (tenant_id, asset_id, dataset_id, model_id, job_id,
                mode, simulation, compatibility_report)
            VALUES (%s, %s, %s, %s, %s, 'paced_replay', true, '{}') RETURNING id
        """, (TENANT, TENANT, TENANT, TENANT, TENANT)).fetchone()["id"]
        predictions["Same cycle replay"] = conn.execute("""
            INSERT INTO sentinel_predictions (tenant_id, batch_id, dataset_id, cycle_id, predicted_class, probabilities)
            SELECT tenant_id, %s, dataset_id, cycle_id, predicted_class, probabilities
            FROM sentinel_predictions WHERE tenant_id = %s AND id = %s RETURNING id
        """, (batch, TENANT, predictions["HTTP review"])).fetchone()["id"]
        return predictions


def signed_in(url, number, password):
    client = Client(url)
    client.login(f"s01-{number}@example.com", password)
    return client


def verify_storage(store, prediction, annotation, accepted, request, other_prediction):
    cycle = UUID(prediction["cycle_id"])
    with store.transaction() as conn:
        scope(conn, TENANT)
        outcome = conn.execute("""
            SELECT c.reference_target, a.target, a.id AS annotation_id,
                (SELECT holdout_state FROM sentinel_split_protocols WHERE tenant_id = %s AND id = %s) AS holdout,
                (SELECT count(*) FROM sentinel_evaluation_exposures WHERE tenant_id = %s) AS exposures
            FROM sentinel_cycles c
            JOIN sentinel_annotations a ON (a.tenant_id, a.cycle_id) = (c.tenant_id, c.id)
            WHERE c.tenant_id = %s AND c.id = %s AND a.status = 'accepted'
        """, (TENANT, TENANT, TENANT, TENANT, cycle)).fetchone()
        require(outcome == {"reference_target": 2, "target": accepted["target"],
                            "annotation_id": UUID(accepted["id"]), "holdout": "sealed", "exposures": 1},
                "Correction changed a reference target or exposure, or published the wrong accepted label.")
        logs = conn.execute("""
            SELECT a.actor_id, a.action, e.payload
            FROM audit_events a JOIN tenant_events e
                ON e.tenant_id = a.tenant_id AND e.xmin = a.xmin
                AND e.payload->>'resource_id' = a.resource_id::text
            WHERE a.tenant_id = %s AND e.topic = 'review.updated'
                AND a.resource_id IN (%s, %s)
            ORDER BY e.id
        """, (TENANT, UUID(prediction["id"]), UUID(annotation["id"]))).fetchall()
        require([(row["actor_id"], row["action"]) for row in logs] ==
                [(EDITOR, "acknowledge"), (EDITOR, "submit_annotation"), (OWNER, "review_annotation")]
                and all(set(row["payload"]) == {"resource_id", "resource_kind"} for row in logs),
                "Authorized audit actions and private SSE effects must commit once per mutation.")

    try:
        with store.transaction() as conn:
            scope(conn, TENANT)
            conn.execute("UPDATE sentinel_annotations SET source = 'overwritten' WHERE tenant_id = %s AND id = %s",
                         (TENANT, UUID(annotation["id"])))
    except CheckViolation:
        pass
    else:
        raise PrerequisiteError("The ordinary runtime login could rewrite annotation provenance.")

    try:
        with store.transaction() as conn:
            scope(conn, TENANT)
            conn.execute("""
                INSERT INTO sentinel_annotations
                    (tenant_id, cycle_id, label_request_id, target, source, notes, submitted_by,
                     status, reviewed_by, reviewed_at, review_reason)
                VALUES (%s, %s, %s, 1, 'fixture', '', %s, 'accepted', %s, now(), 'Skip submission')
            """, (TENANT, cycle, UUID(request["id"]), EDITOR, OWNER))
    except CheckViolation:
        pass
    else:
        raise PrerequisiteError("The ordinary runtime login inserted an accepted annotation directly.")

    try:
        with store.transaction() as conn:
            scope(conn, TENANT)
            conn.execute("""
                INSERT INTO sentinel_annotations (tenant_id, cycle_id, label_request_id, target, source, notes, submitted_by)
                SELECT tenant_id, cycle_id, %s, 1, 'wrong cycle fixture', '', %s FROM sentinel_predictions
                WHERE tenant_id = %s AND id = %s
            """, (UUID(request["id"]), EDITOR, TENANT, other_prediction))
    except ForeignKeyViolation:
        return
    raise PrerequisiteError("The runtime inserted an annotation for a cycle outside its label request.")


def verify_http(store, manager, predictions, password):
    root = f"{BASE}/predictions/{predictions['HTTP review']}"
    duplicate_cycle = f"{BASE}/predictions/{predictions['Same cycle replay']}"
    other_cycle = f"{BASE}/predictions/{predictions['Unread boundary']}"
    acknowledge = root + "/acknowledgements"
    question = {"question": "What did the synthetic inspection record show?"}
    label = {"target": 1, "source": "Generated inspection sheet A", "notes": "Fixture observation."}
    accept = {"decision": "accepted", "reason": "Compared with the supplied fixture evidence."}
    with serve(store) as url:
        editor, owner, viewer = (signed_in(url, role, password) for role in (2, 1, 3))
        prediction = viewer.call(root, 200)
        require(prediction["accepted_label"] is None and prediction["acknowledged_at"] is None,
                "Initial prediction incorrectly exposed a source label or acknowledgement.")
        unread = f"{BASE}/predictions?acknowledged=false"
        unread_ids = [row["id"] for row in viewer.call(unread, 200)["items"]]
        unread_limit = unread_ids.index(prediction["id"]) + 1
        unread_cursor = viewer.call(f"{unread}&limit={unread_limit}", 200)["next_cursor"]
        require(unread_cursor == prediction["id"], "The fixture prediction must anchor a page with unread records after it.")
        note = {"note": "Seen during fixture review."}
        editor.call(acknowledge, 403, key="s09-acknowledge", payload=note, csrf=False)
        editor.call(acknowledge, 400, payload=note)
        viewer.call(acknowledge, 403, key="s09-acknowledge", payload=note)
        seen = editor.call(acknowledge, 200, key="s09-acknowledge", payload=note)
        require(seen["acknowledged_by"] == str(EDITOR) and seen["acknowledgement_note"] == note["note"]
                and seen["acknowledged_at"] and seen["accepted_label"] is None
                and editor.call(acknowledge, 200, key="s09-acknowledge", payload=note) == seen,
                "Acknowledgement created a label, lost provenance or changed during replay.")
        editor.call(acknowledge, 409, key="s09-acknowledge", payload={"note": "Changed note."})
        owner.call(acknowledge, 409, key="s09-other-acknowledge", payload=note)
        with store.transaction() as conn:
            scope(conn, TENANT)
            count = conn.execute("""
                SELECT count(*) AS n FROM sentinel_annotations WHERE tenant_id = %s AND cycle_id = %s
            """, (TENANT, UUID(prediction["cycle_id"]))).fetchone()["n"]
        require(count == 0 and viewer.call(root, 200) == seen, "Acknowledgement wrote an annotation or changed on read.")
        after_cursor = viewer.call(f"{unread}&cursor={unread_cursor}", 200)["items"]
        require([row["id"] for row in after_cursor] == unread_ids[unread_limit:],
                "Acknowledgement broke paging from a previously unread prediction.")
        with manager.transaction() as conn:
            conn.execute("UPDATE memberships SET role = 'viewer' WHERE tenant_id = %s AND user_id = %s",
                         (TENANT, EDITOR))
        editor.call(acknowledge, 403, key="s09-acknowledge", payload=note)
        with manager.transaction() as conn:
            conn.execute("UPDATE memberships SET role = 'editor' WHERE tenant_id = %s AND user_id = %s",
                         (TENANT, EDITOR))

        create_request = root + "/label-requests"
        viewer.call(create_request, 403, key="s09-label-request", payload=question)
        editor.call(create_request, 422, key="s09-label-request", payload={"question": "   "})
        older_request = editor.call(other_cycle + "/label-requests", 201, key="s09-older-request", payload=question)
        request = editor.call(create_request, 201, key="s09-label-request", payload=question)
        require(request["requested_by"] == str(EDITOR) and request["cycle_id"] == prediction["cycle_id"]
                and request["status"] == "open", "The request lost its prediction, actor or initial state.")
        owner.call(duplicate_cycle + "/label-requests", 409, key="s09-duplicate-cycle-request", payload=question)
        queue = f"{BASE}/label-requests?prediction_id={prediction['id']}"
        require(viewer.call(queue + "&status=open", 200)["items"] == [request]
                and viewer.call(f"{BASE}/label-requests?prediction_id={predictions['Same cycle replay']}", 200)
                ["items"] == [request] and viewer.call(root, 200)["accepted_label"] is None,
                "The open request changed ground truth or failed to follow its persisted cycle.")
        annotations = f"{BASE}/label-requests/{request['id']}/annotations"
        open_queue = f"{BASE}/label-requests?status=open&limit=1"
        request_cursor = viewer.call(open_queue, 200)["next_cursor"]
        require(request_cursor == request["id"], "The newest open request must anchor the first queue page.")
        viewer.call(annotations, 403, key="s09-submit-label", payload=label)
        editor.call(annotations, 422, key="s09-submit-label", payload={**label, "source": "\x00"})
        editor.call(annotations, 422, key="s09-submit-label", payload={**label, "target": True})
        label_row = editor.call(annotations, 201, key="s09-submit-label", payload=label)
        require(label_row["status"] == "submitted" and label_row["submitted_by"] == str(EDITOR)
                and label_row["created_at"] and label_row["reviewed_at"] is None
                and all(label_row[field] == value for field, value in label.items())
                and viewer.call(root, 200)["accepted_label"] is None
                and viewer.call(queue + "&status=submitted", 200)["items"][0]["id"] == request["id"],
                "Submitting an annotation set ground truth or lost its human provenance.")
        require(viewer.call(f"{open_queue}&cursor={request_cursor}", 200)["items"] == [older_request],
                "Submission broke paging from a previously open request.")
        editor.call(annotations, 409, key="s09-another-submit", payload=label)
        review = f"{BASE}/annotations/{label_row['id']}/review"
        viewer.call(review, 403, key="s09-review-label", payload=accept)
        owner.call(review, 403, key="s09-review-label", payload=accept, csrf=False)
        owner.call(review, 422, key="s09-review-label", payload={**accept, "reason": "  "})

        barrier = Barrier(2)

        def decide(index):
            client = signed_in(url, 1, password)
            barrier.wait(timeout=10)
            try:
                return client.call(review, 200, key=f"s09-review-label-{index}", payload=accept)
            except PrerequisiteError as error:
                if "returned 409/ANNOTATION_NOT_SUBMITTED" not in str(error):
                    raise
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(decide, range(2)))
        winners = [(index, row) for index, row in enumerate(outcomes) if row is not None]
        require(len(winners) == 1 and winners[0][1]["status"] == "accepted",
                "Competing review actions failed to produce exactly one acceptance.")
        index, first_accepted = winners[0]
        require(owner.call(review, 200, key=f"s09-review-label-{index}", payload=accept) == first_accepted
                and first_accepted["reviewed_by"] == str(OWNER) and first_accepted["reviewed_at"]
                and first_accepted["review_reason"] == accept["reason"]
                and viewer.call(root, 200)["accepted_label"] == label["target"]
                and viewer.call(duplicate_cycle, 200)["accepted_label"] == label["target"]
                and viewer.call(other_cycle, 200)["accepted_label"] is None,
                "Ground truth failed to follow the separate, audited review for exactly the persisted cycle.")

        correction = editor.call(create_request, 201, key="s09-request-correction", payload=question)
        correction_annotations = f"{BASE}/label-requests/{correction['id']}/annotations"
        replacement = {"target": 0, "source": "Generated inspection sheet B", "notes": "Corrected observation."}
        proposed = editor.call(correction_annotations, 201, key="s09-submit-correction", payload=replacement)
        correction_review = f"{BASE}/annotations/{proposed['id']}/review"
        rejected = owner.call(correction_review, 200, key="s09-reject-correction",
                              payload={"decision": "rejected", "reason": "Fixture evidence was incomplete."})
        require(rejected["status"] == "rejected" and rejected["reviewed_by"] == str(OWNER)
                and viewer.call(root, 200)["accepted_label"] == 1
                and viewer.call(queue + "&status=open", 200)["items"][0]["id"] == correction["id"],
                "Rejection removed ground truth or failed to reopen the request.")
        replacement["notes"] = "Complete corrected evidence."
        proposed = editor.call(correction_annotations, 201, key="s09-submit-correction-again", payload=replacement)
        accepted = owner.call(f"{BASE}/annotations/{proposed['id']}/review", 200,
                              key="s09-accept-correction", payload=accept)
        history = viewer.call(annotations, 200)["items"]
        require(history == [{**first_accepted, "status": "superseded", "superseded_by_annotation_id": accepted["id"]}]
                and viewer.call(root, 200)["accepted_label"] == 0,
                "Correction deleted or overwrote the prior source, actor, decision, or review time.")
        first_page = viewer.call(correction_annotations + "?limit=1", 200)
        second_page = viewer.call(correction_annotations + f"?limit=1&cursor={first_page['next_cursor']}", 200)
        require(first_page["items"] == [accepted] and second_page == {"items": [rejected], "next_cursor": None},
                "Annotation history did not page in stable order.")
        viewer.call(annotations + f"?cursor={accepted['id']}", 404)
        owner.call(f"/api/v1/tenants/{OTHER}/label-requests/{correction['id']}/annotations", 404)
        owner.call(f"/api/v1/tenants/{OTHER}/annotations/{accepted['id']}/review", 404,
                   key="s09-cross-tenant-review", payload=accept)
        editor.call(f"/api/v1/tenants/{OTHER}/label-requests", 403)
        owner.call(f"{BASE}/label-requests/{OTHER}/annotations", 404)
        owner.call(f"{BASE}/predictions/{OTHER}/label-requests", 404, key="s09-cross-tenant-request", payload=question)
        editor.call(other_cycle + "/acknowledgements", 409, key="s09-acknowledge", payload=note)
        require(viewer.call(f"{BASE}/predictions?acknowledged=true", 200)["items"][0]["id"] == prediction["id"],
                "Acknowledgement filter failed to include the seen prediction.")
        require(editor.call(duplicate_cycle + "/acknowledgements", 200, key="s09-ack-replay", payload=note)
                ["accepted_label"] == 0, "Acknowledging a second prediction changed the accepted cycle label.")
        verify_storage(store, prediction, label_row, accepted, request, predictions["Unread boundary"])
    with serve(store) as url:
        viewer = signed_in(url, 3, password)
        require(viewer.call(root, 200)["accepted_label"] == 0 and viewer.call(annotations, 200)["items"] == history,
                "The accepted correction or original provenance changed after API restart.")


def main(browser=False):
    migration, runtime = configured_logins()
    schema = f"sentinel_s09_{uuid4().hex}"
    sql(migration, rf"""
        BEGIN;
        CREATE SCHEMA "{schema}";
        SELECT format('GRANT USAGE ON SCHEMA %I TO %I', '{schema}', rolname)
        FROM pg_roles WHERE rolname = {literal(runtime.username)}
        \gexec
        COMMIT;
    """, "disposable S09 schema setup")
    try:
        require(migrate(migration, runtime, schema) == "created", "S09 clean migration failed.")
        fixtures = (SQL_FIXTURES / "s01_fixtures.sql").read_text(encoding="utf-8")
        sql(migration, f"BEGIN;\n{schema_path(schema)}\n{fixtures}\nCOMMIT;", "S09 fixture setup")
        password = token_urlsafe(24)
        manager, store = Store(migration, schema), Store(runtime, schema)
        predictions = seed_predictions(manager, password)
        verify_http(store, manager, predictions, password)
        print("S09 PostgreSQL and HTTP review passed acknowledgement isolation, provenance, concurrent acceptance, "
              "rejection, corrections, restart, CSRF, idempotency and tenant authorization.", flush=True)
        if browser:
            with serve(store, port=8103):
                result = subprocess.run([executable("node"), "frontend/tests/review.integration.mjs"], input=json.dumps({
                    "prediction": str(predictions["Browser review"]), "password": password,
                }).encode(), cwd=ROOT, timeout=90)
            require(result.returncode == 0, "The S09 Chromium workflow failed.")
    finally:
        sql(migration, f'DROP SCHEMA "{schema}" CASCADE;', "disposable S09 schema cleanup")


if __name__ == "__main__":
    try:
        main("--browser" in sys.argv[1:])
    except PrerequisiteError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
