"""Read a single validated cycle from its immutable archive."""

from hashlib import file_digest
from tempfile import TemporaryFile

from backend.app.archives import ArchiveLimits, ArchiveRejected, parse_stream
from backend.app.validation_store import MIB, Problem, not_found


def signal_source(conn, tenant, cycle):
    row = conn.execute("""
        SELECT c.source_cycle_key, d.file_id, d.source_sha256, d.format,
               COALESCE(s.max_upload_mb, 100) AS max_upload_mb,
               COALESCE(s.max_expanded_mb, 2048) AS max_expanded_mb
        FROM sentinel_cycles c
        JOIN sentinel_datasets d ON (d.tenant_id, d.id) = (c.tenant_id, c.dataset_id)
        JOIN stored_files f ON (f.tenant_id, f.id) = (d.tenant_id, d.file_id)
        LEFT JOIN sentinel_settings s ON s.tenant_id = d.tenant_id
        WHERE c.tenant_id = %s AND c.id = %s AND c.validation_status = 'valid'
          AND d.status = 'valid' AND f.status = 'available' AND f.sha256 = d.source_sha256
    """, (tenant, cycle)).fetchone()
    if row is None:
        raise not_found()
    return row


def render_series(channel, samples, max_points):
    count = len(samples)
    downsample = count > max_points
    if downsample:
        # Keep the observed minimum and maximum in each bucket, in native time order.
        buckets = max_points // 2
        indices = []
        for bucket in range(buckets):
            window = range(bucket * count // buckets, (bucket + 1) * count // buckets)
            low = min(window, key=samples.__getitem__)
            high = max(window, key=samples.__getitem__)
            indices.extend(sorted({low, high}))
    else:
        indices = range(count)
    rate = channel.sample_rate_hz
    return {
        "sensor_id": channel.sensor_id,
        "unit": channel.unit,
        "sample_rate_hz": rate,
        "sample_count": count,
        "downsampled_for_display": downsample,
        "display_method": "Min/max per display bucket" if downsample else "All native samples",
        "points": [{"t_seconds": index / rate, "value": samples[index]} for index in indices],
    }


def read_signals(store, tenant, cycle, row, max_points):
    series = []

    def collect(_key, channel, samples):
        series.append(render_series(channel, samples, max_points))

    path = store.archive_path(tenant, row["file_id"])
    limits = ArchiveLimits(
        max_archive_bytes=row["max_upload_mb"] * MIB, max_expanded_bytes=row["max_expanded_mb"] * MIB,
    )
    try:
        with path.open("rb") as source:
            source.seek(0, 2)
            if source.tell() > limits.max_archive_bytes:
                raise Problem(409, "SIGNAL_ARCHIVE_LIMIT", "The stored archive exceeds the workspace upload limit.")
            source.seek(0)
            if file_digest(source, "sha256").hexdigest() != row["source_sha256"]:
                raise Problem(409, "SIGNAL_HASH_MISMATCH", "The stored original failed its integrity check.")
            source.seek(0)
            with TemporaryFile(dir=path.parent) as scratch:
                archive = parse_stream(source, row["format"], limits, on_signal=collect, scratch=scratch,
                                       signal_cycle=row["source_cycle_key"])
    except ArchiveRejected:
        raise Problem(409, "SIGNAL_ARCHIVE_INVALID", "The stored archive could not be read within workspace limits.") from None
    if not series:
        raise Problem(409, "SIGNAL_CYCLE_MISSING", "The stored archive does not contain this recorded cycle.")
    return {"cycle_id": cycle, "duration_seconds": archive.schema.duration_seconds, "series": series}
