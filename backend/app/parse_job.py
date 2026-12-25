"""Isolated, bounded archive parser invoked by the validation worker."""

from dataclasses import asdict
from hashlib import file_digest
import json
from pathlib import Path
import sys

from backend.app.archives import ArchiveLimits, ArchiveRejected, parse_archive
from backend.app.supervisor import watch_worker


def main() -> int:
    path, archive_format, expected_digest, max_upload, max_expanded = sys.argv[1:]
    archive = Path(path)
    try:
        with archive.open("rb") as source:
            if file_digest(source, "sha256").hexdigest() != expected_digest:
                return 2
        parsed = parse_archive(archive, archive_format=archive_format, limits=ArchiveLimits(
            max_archive_bytes=int(max_upload), max_expanded_bytes=int(max_expanded),
        ))
        result = {"parsed": asdict(parsed)}
    except ArchiveRejected as rejected:
        result = {"findings": [asdict(finding) for finding in rejected.findings]}
    except Exception:
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    watch_worker()
    sys.exit(main())
