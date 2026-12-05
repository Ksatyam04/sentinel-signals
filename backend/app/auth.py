"""Loopback session and browser CSRF gateway."""

from collections import deque
from hashlib import sha256
from hmac import compare_digest
import re
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request, Response
from psycopg import errors

from backend.app.store import API_ORIGIN, WEB_ORIGIN
from backend.app.validation_store import Problem

SESSION = "sentinel_session"
CSRF_COOKIE = "sentinel_csrf"
PREAUTH = "sentinel_preauth"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
ORIGINS = {API_ORIGIN, WEB_ORIGIN}
PASSWORDS = PasswordHasher()


def token_digest(value: str | None) -> str | None:
    return sha256(value.encode()).hexdigest() if value and TOKEN.fullmatch(value) else None


def session_digest(request: Request) -> str | None:
    return token_digest(request.cookies.get(SESSION))


def request_origin(request: Request, *, mutation: bool = True) -> str:
    origin = request.headers.get("origin")
    if origin is None and not mutation:
        origin = f"http://{request.headers.get('host', '')}"
    if origin not in ORIGINS or request.headers.get("sec-fetch-site") == "cross-site":
        raise Problem(403, "ORIGIN_DENIED", "This request must come from the local workbench.")
    return origin


def unauthenticated() -> Problem:
    return Problem(401, "AUTHENTICATION_REQUIRED", "Sign in to open this workspace.")


def csrf_denied() -> Problem:
    return Problem(403, "CSRF_DENIED", "Refresh the page and try the action again.")


def preauth_digest(token: str, origin: str) -> str:
    return sha256(f"{origin}|{token}".encode()).hexdigest()


class Auth:
    def __init__(self, store):
        self.store = store
        self.dummy_hash = PASSWORDS.hash(token_urlsafe(32))
        self.lock = Lock()
        self.attempts = deque()
        self.issues = deque()

    def throttle(self, hits: deque, limit: int) -> None:
        with self.lock:
            now = monotonic()
            while hits and hits[0] <= now - 60:
                hits.popleft()
            if len(hits) >= limit:
                raise Problem(429, "AUTH_RATE_LIMIT", "Wait a minute before trying again.")
            hits.append(now)

    def info(self, conn, digest: str | None):
        if digest is None:
            return None
        return conn.execute("SELECT * FROM sentinel_session_info(%s)", (digest,)).fetchone()

    def csrf(self, request: Request, response: Response) -> dict:
        origin = request_origin(request, mutation=False)
        with self.store.transaction() as conn:
            session = self.info(conn, session_digest(request))
            if session is not None:
                token = request.cookies.get(CSRF_COOKIE)
                if token_digest(token) != session["csrf_hash"]:
                    raise unauthenticated()
                return {"csrf_token": token, "expires_at": session["expires_at"]}

            self.throttle(self.issues, 120)
            token = token_urlsafe(32)
            expiry = conn.execute("SELECT sentinel_issue_preauth(%s) AS expiry",
                                  (preauth_digest(token, origin),)).fetchone()["expiry"]
        set_cookie(response, PREAUTH, token, 600)
        return {"csrf_token": token, "expires_at": expiry}

    def login(self, request: Request, response: Response, email: str, password: str) -> dict:
        origin = request_origin(request)
        self.throttle(self.attempts, 30)
        token = request.headers.get("x-csrf-token")
        cookie = request.cookies.get(PREAUTH)
        if token_digest(token) is None or token_digest(cookie) is None or not compare_digest(token, cookie):
            raise csrf_denied()
        with self.store.transaction() as conn:
            consumed = conn.execute("SELECT sentinel_consume_preauth(%s) AS used",
                                    (preauth_digest(token, origin),)).fetchone()["used"]
            if not consumed:
                raise csrf_denied()
            user = conn.execute("SELECT * FROM sentinel_credentials(%s)", (email,)).fetchone()

        try:
            PASSWORDS.verify(user["password_hash"] if user else self.dummy_hash, password)
        except (InvalidHashError, VerificationError):
            raise Problem(401, "INVALID_CREDENTIALS", "Check the email address and password.") from None
        if user is None:
            raise Problem(401, "INVALID_CREDENTIALS", "Check the email address and password.")

        session, csrf = token_urlsafe(32), token_urlsafe(32)
        digest = token_digest(session)
        with self.store.transaction() as conn:
            started = conn.execute("SELECT sentinel_start_session(%s, %s, %s, %s, %s) AS started",
                                   (user["id"], user["password_hash"], session_digest(request),
                                    digest, token_digest(csrf))).fetchone()["started"]
            if not started:
                raise unauthenticated()
            identity = self.info(conn, digest)["identity"]
        response.delete_cookie(PREAUTH)
        set_cookie(response, SESSION, session, 43200)
        set_cookie(response, CSRF_COOKIE, csrf, 43200)
        return identity

    def me(self, request: Request) -> dict:
        with self.store.transaction() as conn:
            session = self.info(conn, session_digest(request))
            if session is None:
                raise unauthenticated()
            return session["identity"]

    def logout(self, request: Request, response: Response) -> None:
        request_origin(request)
        digest = session_digest(request)
        if digest is None:
            raise unauthenticated()
        with self.store.transaction() as conn:
            ended = conn.execute("SELECT sentinel_end_session(%s, %s) AS ended",
                                 (digest, token_digest(request.headers.get("x-csrf-token")))).fetchone()["ended"]
            if not ended:
                raise csrf_denied()
        response.delete_cookie(SESSION)
        response.delete_cookie(CSRF_COOKIE)


def set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(name, value, max_age=max_age, httponly=True, samesite="lax")


def authorize(conn, request: Request, tenant, operation: str = "read") -> dict:
    digest = session_digest(request)
    if digest is None:
        raise unauthenticated()
    csrf, key = None, None
    if operation != "read":
        request_origin(request)
        csrf = token_digest(request.headers.get("x-csrf-token"))
        if csrf is None:
            raise csrf_denied()
        key = request.headers.get("idempotency-key")
        if not key or not re.fullmatch(r"[!-~]{8,128}", key):
            raise Problem(400, "IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key of 8–128 visible characters.")
    try:
        actor = conn.execute("SELECT * FROM sentinel_authorize(%s, %s, %s, %s, %s)",
                             (digest, tenant, operation, csrf, key)).fetchone()
    except errors.InvalidAuthorizationSpecification:
        raise unauthenticated() from None
    except errors.InsufficientPrivilege:
        raise Problem(403, "WORKSPACE_ACCESS_DENIED", "Your session cannot perform this workspace action.") from None
    return {**actor, "key": key}
