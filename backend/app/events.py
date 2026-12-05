"""Committed, resumable tenant event streaming."""

import asyncio
import json
import re

from psycopg import Error as DatabaseError
from starlette.concurrency import run_in_threadpool

from backend.app.auth import authorize
from backend.app.validation_store import Problem

EVENT_WINDOW = 1000
BATCH = 100


def parse_cursor(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    if not re.fullmatch(r"[0-9]{1,19}", value) or int(value) > 9223372036854775807:
        raise Problem(400, "INVALID_EVENT_CURSOR", "The event cursor must be a valid event ID.")
    return int(value)


def read_events(store, request, tenant, cursor):
    with store.transaction() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        authorize(conn, request, tenant)
        latest = conn.execute("""
            SELECT id FROM tenant_events WHERE tenant_id = %s ORDER BY id DESC LIMIT 1
        """, (tenant,)).fetchone()
        latest_id = latest["id"] if latest else 0
        valid = False
        if cursor == 0:
            # Zero represents an empty start, including when other tenants already had events.
            valid = not conn.execute("""
                SELECT 1 FROM tenant_events WHERE tenant_id = %s
                ORDER BY id DESC OFFSET %s LIMIT 1
            """, (tenant, EVENT_WINDOW)).fetchone()
        elif cursor is not None:
            valid = conn.execute("""
                SELECT EXISTS (
                    SELECT FROM (SELECT id FROM tenant_events WHERE tenant_id = %s
                                 ORDER BY id DESC LIMIT %s) recent WHERE id = %s
                ) AS found
            """, (tenant, EVENT_WINDOW, cursor)).fetchone()["found"]
        if not valid:
            reason = "initial_snapshot" if cursor is None else "cursor_unavailable"
            return [{"id": latest_id, "topic": "resync_required", "payload": {"reason": reason}}]
        return conn.execute("""
            SELECT id, topic, payload FROM tenant_events
            WHERE tenant_id = %s AND id > %s ORDER BY id LIMIT %s
        """, (tenant, cursor, BATCH)).fetchall()


async def stream(store, request, tenant, cursor, first):
    yield "retry: 2000\n\n"
    rows = first
    while not await request.is_disconnected():
        for row in rows:
            cursor = row["id"]
            payload = json.dumps(row["payload"], separators=(",", ":"))
            yield f"id: {cursor}\nevent: {row['topic']}\ndata: {payload}\n\n"
        if len(rows) < BATCH:
            if not rows:
                yield ": keepalive\n\n"
            await asyncio.sleep(2)
        try:
            rows = await run_in_threadpool(read_events, store, request, tenant, cursor)
        except (Problem, OSError, DatabaseError):
            return
