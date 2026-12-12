"""Private, content-checked files for experiment inputs and outputs."""

from dataclasses import dataclass
from hashlib import file_digest
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from backend.app.validation_store import Problem


FORMATS = {"parquet": "application/vnd.apache.parquet", "json": "application/json"}


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False), encoding="utf-8")


def read_json(path):
    return json.loads(path.read_bytes())


def digest_file(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


@dataclass(frozen=True)
class Artifact:
    id: UUID
    key: str
    digest: str
    size: int
    mime: str
    path: Path

    def insert(self, conn, tenant, actor):
        conn.execute("""
            INSERT INTO stored_files(id, tenant_id, storage_key, sha256, size_bytes, mime_type, status, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, 'available', %s)
        """, (self.id, tenant, self.key, self.digest, self.size, self.mime, actor))


def finalize(store, tenant, staged, extension):
    record = uuid4()
    key = f"{tenant}/{record}.{extension}"
    path = store.artifacts / key
    path.parent.mkdir(parents=True, exist_ok=True)
    with staged.open("r+b") as handle:
        digest = file_digest(handle, "sha256").hexdigest()
        size = handle.tell()
        os.fsync(handle.fileno())
    staged.rename(path)
    return Artifact(record, key, digest, size, FORMATS[extension], path)


def artifact_path(store, tenant, file_id, extension):
    # Derive the path from typed application IDs, never a stored or user-supplied path.
    return store.artifacts / str(tenant) / f"{UUID(str(file_id))}.{extension}"


def read_artifact(store, tenant, file_id, digest, extension):
    path = artifact_path(store, tenant, file_id, extension)
    if digest_file(path) != digest:
        raise Problem(409, "ARTIFACT_HASH_MISMATCH", "The stored experiment input failed its integrity check.")
    return path
