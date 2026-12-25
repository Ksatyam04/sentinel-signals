"""Create two restricted, disposable databases for the native recovery test."""

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from secrets import token_urlsafe
from shutil import rmtree
import socket
import subprocess
import sys
from tempfile import mkdtemp

from backend.app.database import literal, sql
from scripts.runtime import LOOPBACK, RECOVERY_DATABASES, ROOT, DatabaseLogin, PrerequisiteError, executable, inspect_database


def private_port():
    with socket.socket() as probe:
        if sys.platform == "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind((LOOPBACK, 0))
        port = probe.getsockname()[1]
    if not 49152 <= port <= 65535:
        raise PrerequisiteError("The disposable instance needs an available high loopback port.")
    return port


def postgres_tool(name, *args):
    suffix = ".exe" if sys.platform == "win32" else ""
    program = Path(executable("psql")).with_name(name + suffix)
    try:
        subprocess.run([str(program), *args], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=110, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as error:
        raise PrerequisiteError(f"Could not run {name} for the disposable PostgreSQL instance ({type(error).__name__}).") from None


def create_restricted_databases(admin):
    source, target = RECOVERY_DATABASES
    migration = DatabaseLogin("s11_migration", token_urlsafe(32), source, admin.port)
    runtime = DatabaseLogin("s11_runtime", token_urlsafe(32), source, admin.port)
    sql(admin, f"""
        CREATE ROLE s11_migration LOGIN PASSWORD {literal(migration.password)}
          NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
        CREATE ROLE s11_runtime LOGIN PASSWORD {literal(runtime.password)}
          NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
        CREATE DATABASE {source} OWNER s11_migration;
        CREATE DATABASE {target} OWNER s11_migration;
        REVOKE CONNECT, TEMPORARY ON DATABASE {source}, {target} FROM PUBLIC;
        GRANT CONNECT ON DATABASE {source}, {target} TO s11_runtime;
    """, "provision two disposable S11 databases")
    endpoints = (migration, runtime, replace(migration, database=target), replace(runtime, database=target))
    for login in endpoints:
        if not inspect_database(login, "isolated Sentinel drill")["ordinary"]:
            raise PrerequisiteError("The disposable drill role is not restricted.")
    return endpoints


@contextmanager
def isolated_databases():
    port = private_port()
    cache = (ROOT / ".cache").resolve()
    cache.mkdir(exist_ok=True)
    folder = Path(mkdtemp(prefix="s11-cluster-", dir=cache)).resolve()
    if folder.parent != cache or not folder.name.startswith("s11-cluster-"):
        raise PrerequisiteError("The disposable cluster directory is outside the expected workspace.")
    data = folder / "data"
    admin = DatabaseLogin("s11_bootstrap", token_urlsafe(32), "postgres", port)
    password_file = folder / "bootstrap-password"
    try:
        password_file.write_text(admin.password + "\n", encoding="ascii")
        try:
            postgres_tool("initdb", "-D", str(data), "--username", admin.username,
                          "--pwfile", str(password_file), "--auth", "scram-sha-256",
                          "--encoding", "UTF8", "--locale", "C")
        finally:
            password_file.unlink(missing_ok=True)
        postgres_tool("pg_ctl", "start", "-D", str(data), "-l", str(folder / "postgres.log"), "-w", "-t", "55",
                      "-o", f"-h {LOOPBACK} -p {port} -c shared_buffers=32MB -c max_connections=14")
        print(f"S11 created an isolated PostgreSQL instance on loopback port {port}.", flush=True)
        yield create_restricted_databases(admin)
    finally:
        if (data / "postmaster.pid").is_file():
            postgres_tool("pg_ctl", "stop", "-D", str(data), "-m", "fast", "-w", "-t", "55")
        rmtree(folder)
