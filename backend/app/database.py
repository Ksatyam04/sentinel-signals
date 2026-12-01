"""Private native PostgreSQL command transport for migrations and local checks."""

import re
import subprocess

from scripts.runtime import (
    ROOT, DatabaseLogin, PrerequisiteError, database_environment, database_login,
    executable, inspect_database, read_local_config, runtime_database,
)


def configured_logins() -> tuple[DatabaseLogin, DatabaseLogin]:
    config = read_local_config(ROOT / ".env.local")
    runtime_info = runtime_database(config)
    key = "MIGRATION_DATABASE_URL"
    migration = database_login(config, key)
    migration_info = inspect_database(migration, key)
    if migration_info["role"] == runtime_info["role"]:
        raise PrerequisiteError("Configure separate database logins for runtime and migrations.")
    return migration, database_login(config, "DATABASE_URL")


def literal(value: str) -> str:
    # SQL scripts run with standard_conforming_strings=on.
    return "'" + value.replace("'", "''") + "'"


def sql(login: DatabaseLogin, source: str, stage: str, *, read_only: bool = False) -> str:
    options = (
        "-c standard_conforming_strings=on -c statement_timeout=12000 "
        "-c lock_timeout=5000 -c idle_in_transaction_session_timeout=15000"
    )
    if read_only:
        options += " -c default_transaction_read_only=on"
    try:
        result = subprocess.run(
            [executable("psql"), "-X", "--no-password", "--quiet", "--tuples-only",
             "--no-align", "--set=ON_ERROR_STOP=1", "--set=VERBOSITY=sqlstate", "--file=-"],
            input=source, cwd=ROOT, env=database_environment(login, options),
            capture_output=True, encoding="utf-8", errors="replace", timeout=45, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise PrerequisiteError(f"PostgreSQL could not finish {stage}.") from None
    if result.returncode:
        match = re.search(r"ERROR:\s+([0-9A-Z]{5})\b", result.stderr)
        line = re.search(r"psql:<stdin>:(\d+):", result.stderr)
        detail = f" (SQLSTATE {match[1]})" if match else ""
        location = f" at script line {line[1]}" if line else ""
        raise PrerequisiteError(f"PostgreSQL failed {stage}{location}{detail}.")
    return result.stdout.strip()
