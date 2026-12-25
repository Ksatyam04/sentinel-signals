"""Native runtime configuration and read-only PostgreSQL checks."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
LOOPBACK = "127.0.0.1"
DATABASE = "sentinel_dev"
DATABASE_PORT = 5433
RECOVERY_DATABASES = ("sentinel_s11_source", "sentinel_s11_restore")
RECOVERY_RESTORE_DATABASE = RECOVERY_DATABASES[1]
LOCAL_SETTINGS = {
    "APP_ENV": "local",
    "BIND_HOST": LOOPBACK,
    "API_PORT": "8103",
    "WEB_PORT": "5103",
    "DATABASE_PORT": str(DATABASE_PORT),
    "DATABASE_NAME": DATABASE,
}


class PrerequisiteError(Exception):
    """A safe diagnostic suitable for console output and local evidence."""


@dataclass(frozen=True)
class DatabaseLogin:
    username: str = field(repr=False)
    password: str = field(repr=False)
    database: str = field(default=DATABASE, repr=False)
    port: int = field(default=DATABASE_PORT, repr=False)


def read_local_config(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        raise PrerequisiteError("Provide a readable .env.local using .env.example.") from None

    settings = {}
    for number, line in enumerate(lines, start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key in settings:
            raise PrerequisiteError(f"Invalid or duplicate .env.local setting on line {number}.")
        settings[key] = value.strip()

    for key, expected in LOCAL_SETTINGS.items():
        if settings.get(key) != expected:
            raise PrerequisiteError(f"Set {key} to {expected} in .env.local for the native runtime.")
    return settings


def database_login(config: dict[str, str], key: str) -> DatabaseLogin:
    try:
        value = config.get(key, "")
        url = urlsplit(value)
        username = unquote(url.username or "", errors="strict")
        password = unquote(url.password or "", errors="strict")
        if (
            url.scheme in {"postgres", "postgresql"}
            and url.hostname == LOOPBACK
            and url.port == DATABASE_PORT
            and url.path == f"/{DATABASE}"
            and not url.query and not url.fragment
            and username and password
            and not any(ord(char) < 32 for char in value + username + password)
        ):
            return DatabaseLogin(username, password)
    except ValueError:
        pass
    raise PrerequisiteError(
        f"Set {key} to a PostgreSQL URL for {LOOPBACK}:{DATABASE_PORT}/{DATABASE} "
        "with URL-encoded credentials and no connection options."
    )


def executable(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise PrerequisiteError(f"Required executable is missing from PATH ({name}).")
    return path


def capture(command: list[str], error: str, *, env: dict[str, str] | None = None) -> str:
    try:
        result = subprocess.run(
            command, cwd=ROOT, env=env, capture_output=True, encoding="utf-8",
            errors="replace", timeout=10, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise PrerequisiteError(error) from None
    return result.stdout.strip()


def runtime_versions() -> dict[str, str]:
    if sys.version_info[:2] != (3, 12):
        raise PrerequisiteError("Python 3.12 is required for the native runtime.")
    node = capture([executable("node"), "--version"], "Could not read the Node.js version.")
    if not re.fullmatch(r"v24\.\d+\.\d+", node):
        raise PrerequisiteError("Node.js 24 is required for the native runtime.")
    npm = capture([executable("npm.cmd" if os.name == "nt" else "npm"), "--version"],
                  "Could not read the npm version.")
    if not re.fullmatch(r"\d+\.\d+\.\d+", npm):
        raise PrerequisiteError("Could not identify the npm version.")
    psql = capture([executable("psql"), "--version"], "Could not read the psql version.")
    match = re.fullmatch(r"psql \(PostgreSQL\) (17\.\d+)(?:\s.*)?", psql)
    if not match:
        raise PrerequisiteError("The PostgreSQL 17 psql client is required on PATH.")
    return {"python": sys.version.split()[0], "node": node[1:], "npm": npm, "psql": match[1]}


def ensure_ignored_config() -> None:
    capture([executable("git"), "check-ignore", "--", ".env.local"],
            ".env.local must be ignored and untracked in this Git checkout.")


def database_environment(login: DatabaseLogin, options: str) -> dict[str, str]:
    # Inherited PG* overrides could redirect the connection or change its behavior.
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("PG")}
    env.update(
        PGHOST=LOOPBACK, PGPORT=str(login.port), PGDATABASE=login.database,
        PGUSER=login.username, PGPASSWORD=login.password, PGCONNECT_TIMEOUT="5",
        PGCLIENTENCODING="UTF8", PGOPTIONS=options,
    )
    return env


def inspect_database(login: DatabaseLogin, key: str) -> dict:
    env = database_environment(login, "-c default_transaction_read_only=on -c statement_timeout=5000")
    query = """
        SELECT json_build_object(
            'database', current_database(), 'host', host(inet_server_addr()),
            'port', inet_server_port(), 'version', current_setting('server_version_num')::int,
            'read_only', current_setting('transaction_read_only') = 'on',
            'role', session_user,
            'ordinary', current_user = session_user AND NOT (rolsuper OR rolbypassrls)
        ) FROM pg_roles WHERE rolname = session_user
    """
    output = capture(
        [executable("psql"), "-X", "--no-password", "--tuples-only", "--no-align",
         "--set=ON_ERROR_STOP=1", "--command", query],
        f"PostgreSQL check failed for {key} at {LOOPBACK}:{login.port}/{login.database}. "
        "Confirm the existing service and configured login.",
        env=env,
    )
    try:
        result = json.loads(output)
        valid = (
            result["database"] == login.database and result["host"] == LOOPBACK
            and result["port"] == login.port and 170000 <= result["version"] < 180000
            and result["read_only"] is True
        )
    except (ValueError, TypeError, KeyError):
        valid = False
    if not valid:
        raise PrerequisiteError(f"Unexpected PostgreSQL target, major version or transaction mode for {key}.")
    return result


def runtime_database(config: dict[str, str]) -> dict:
    key = "DATABASE_URL"
    result = inspect_database(database_login(config, key), key)
    if result.get("ordinary") is not True:
        raise PrerequisiteError("DATABASE_URL must use a role without SUPERUSER or BYPASSRLS.")
    return result
