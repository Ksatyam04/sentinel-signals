"""Tenant-scoped human review of persisted pump leakage predictions."""

from typing import Annotated, Literal

from fastapi.encoders import jsonable_encoder
from pydantic import Field, StringConstraints

from backend.app.experiment_config import Input
from backend.app.inference_store import read_records
from backend.app.store import emit
from backend.app.validation_store import Problem, audit, not_found, record_submission, replay, request_hash


Note = Annotated[str, StringConstraints(max_length=2000, pattern=r"^[^\x00]*$")]
RequiredNote = Annotated[Note, StringConstraints(strip_whitespace=True, min_length=1)]
LabelStatus = Literal["open", "submitted", "resolved", "cancelled"]


class Acknowledgement(Input):
    note: Note


class LabelRequest(Input):
    question: RequiredNote


class AnnotationInput(Input):
    target: int = Field(ge=0, le=2, strict=True)
    source: Annotated[RequiredNote, StringConstraints(max_length=500)]
    notes: Note


class AnnotationReview(Input):
    decision: Literal["accepted", "rejected"]
    reason: RequiredNote


REQUESTS = """
    SELECT id, prediction_id, cycle_id, question, requested_by, status, created_at
    FROM sentinel_label_requests
"""
ANNOTATIONS = """
    SELECT id, cycle_id, label_request_id, target, source, notes, status, submitted_by, created_at,
           reviewed_by, reviewed_at, review_reason, superseded_by_annotation_id
    FROM sentinel_annotations
"""


def fetch(conn, source, tenant, record):
    row = conn.execute(f"{source} WHERE tenant_id = %s AND id = %s", (tenant, record)).fetchone()
    if row is None:
        raise not_found()
    return row


def page(conn, source, where, values, cursor, limit, *, status=None):
    if cursor is not None:
        # The queue can change status while the anchor's position stays fixed.
        anchor = conn.execute(f"{source} WHERE {where} AND id = %s", (*values, cursor)).fetchone()
        if anchor is None:
            raise not_found()
        where += " AND (created_at, id) < (%s, %s)"
        values += (anchor["created_at"], cursor)
    if status is not None:
        where += " AND status = %s"
        values += (status,)
    rows = conn.execute(f"{source} WHERE {where} ORDER BY created_at DESC, id DESC LIMIT %s",
                        (*values, limit + 1)).fetchall()
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def label_requests(conn, tenant, prediction, status, cursor, limit):
    where, values = "tenant_id = %s", (tenant,)
    if prediction is not None:
        row = read_records(conn, tenant, "predictions", record=prediction)
        where += " AND cycle_id = %s"
        values += (row["cycle_id"],)
    return page(conn, REQUESTS, where, values, cursor, limit, status=status)


def annotations(conn, tenant, label_request, cursor, limit):
    fetch(conn, REQUESTS, tenant, label_request)
    return page(conn, ANNOTATIONS, "tenant_id = %s AND label_request_id = %s",
                (tenant, label_request), cursor, limit)


def acknowledge(conn, tenant, actor, prediction, data):
    changed = conn.execute("""
        UPDATE sentinel_predictions
        SET acknowledged_by = %s, acknowledged_at = clock_timestamp(), acknowledgement_note = %s
        WHERE tenant_id = %s AND id = %s AND acknowledged_at IS NULL
    """, (actor, data["note"], tenant, prediction)).rowcount
    row = read_records(conn, tenant, "predictions", record=prediction)
    if not changed:
        raise Problem(409, "ALREADY_ACKNOWLEDGED", "This prediction has already been acknowledged.")
    return row


def request_label(conn, tenant, actor, prediction, data):
    row = read_records(conn, tenant, "predictions", record=prediction)
    if conn.execute("""
        SELECT 1 FROM sentinel_label_requests
        WHERE tenant_id = %s AND cycle_id = %s AND status IN ('open', 'submitted')
        LIMIT 1
    """, (tenant, row["cycle_id"])).fetchone():
        raise Problem(409, "LABEL_REQUEST_ACTIVE", "This cycle already has an active label request.")
    entry = conn.execute("""
        INSERT INTO sentinel_label_requests (tenant_id, prediction_id, cycle_id, question, requested_by, created_at)
        VALUES (%s, %s, %s, %s, %s, clock_timestamp()) RETURNING id
    """, (tenant, prediction, row["cycle_id"], data["question"], actor)).fetchone()
    return fetch(conn, REQUESTS, tenant, entry["id"])


def set_request_status(conn, tenant, label_request, status):
    conn.execute("UPDATE sentinel_label_requests SET status = %s WHERE tenant_id = %s AND id = %s",
                 (status, tenant, label_request))


def submit_annotation(conn, tenant, actor, label_request, data):
    request = fetch(conn, REQUESTS, tenant, label_request)
    if request["status"] != "open":
        raise Problem(409, "LABEL_REQUEST_NOT_OPEN", "Submit an annotation to an open request.")
    entry = conn.execute("""
        INSERT INTO sentinel_annotations
            (tenant_id, cycle_id, label_request_id, target, source, notes, submitted_by, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, clock_timestamp()) RETURNING id
    """, (tenant, request["cycle_id"], label_request, data["target"], data["source"], data["notes"], actor)).fetchone()
    set_request_status(conn, tenant, label_request, "submitted")
    return fetch(conn, ANNOTATIONS, tenant, entry["id"])


def review_annotation(conn, tenant, actor, annotation, data):
    row = fetch(conn, ANNOTATIONS, tenant, annotation)
    if row["status"] != "submitted" or row["label_request_id"] is None:
        raise Problem(409, "ANNOTATION_NOT_SUBMITTED", "Only pending annotations from a label request can be reviewed.")
    request = fetch(conn, REQUESTS, tenant, row["label_request_id"])
    if request["status"] != "submitted":
        raise Problem(409, "LABEL_REQUEST_NOT_SUBMITTED", "The label request is no longer awaiting review.")
    if data["decision"] == "accepted":
        # The tenant event lock covers both updates and the unique accepted-label index.
        conn.execute("""
            UPDATE sentinel_annotations SET status = 'superseded', superseded_by_annotation_id = %s
            WHERE tenant_id = %s AND cycle_id = %s AND status = 'accepted'
        """, (annotation, tenant, row["cycle_id"]))
    conn.execute("""
        UPDATE sentinel_annotations
        SET status = %s, reviewed_by = %s, reviewed_at = clock_timestamp(), review_reason = %s
        WHERE tenant_id = %s AND id = %s
    """, (data["decision"], actor, data["reason"], tenant, annotation))
    set_request_status(conn, tenant, request["id"], "resolved" if data["decision"] == "accepted" else "open")
    return fetch(conn, ANNOTATIONS, tenant, annotation)


def apply(conn, tenant, principal, action, resource, body, *, kind, status):
    data = body.model_dump()
    actor, key = principal["actor_id"], principal["key"]
    operation = action.__name__
    digest = request_hash({"resource_id": str(resource), **data})
    previous = replay(conn, tenant, actor, operation, key, digest)
    if previous is not None:
        return previous

    result = jsonable_encoder(action(conn, tenant, actor, resource, data))
    record_submission(conn, tenant, actor, operation, key, digest, status, result)
    audit(conn, tenant, actor, operation, kind, result["id"])
    emit(conn, tenant, "review.updated", {"resource_kind": kind, "resource_id": result["id"]})
    return result
