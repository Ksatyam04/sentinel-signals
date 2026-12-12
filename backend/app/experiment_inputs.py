"""Persist native feature rows, then project only development rows to the fitter."""

import pyarrow as pa
import pyarrow.parquet as pq

from backend.app.experiment_artifacts import read_artifact
from backend.app.features import FeatureBatch, FeatureRow, feature_columns
from backend.app.splits import load_split


def arrow_schema(columns):
    return pa.schema([
        pa.field("cycle_key", pa.string(), nullable=False),
        pa.field("canonical_group_sha256", pa.string(), nullable=False),
        *(pa.field(column.name, pa.float64(), nullable=False, metadata={
            "sensor_id": column.sensor_id, "unit": column.unit, "sample_rate_hz": str(column.sample_rate_hz),
        }) for column in columns),
    ])


def write_features(path, batch):
    rows = zip(*[(row.cycle_key, row.canonical_group_sha256, *row.predictors) for row in batch.rows])
    schema = arrow_schema(batch.columns).with_metadata({
        "source_sha256": batch.source_sha256, "archive_format": batch.archive_format,
        "extractor_version": batch.extractor_version, "profile": batch.profile,
    })
    pq.write_table(pa.Table.from_arrays(list(rows), schema=schema), path, compression="zstd")


def read_features(store, tenant, record):
    path = read_artifact(store, tenant, record["artifact_file_id"], record["file_sha256"], "parquet")
    return read_feature_file(path, record)


def read_feature_file(path, record):
    profile = record["configuration"]["profile"]
    columns = feature_columns(profile, record["extractor_version"])
    schema = arrow_schema(columns).with_metadata({
        "source_sha256": record["source_sha256"], "archive_format": record["format"],
        "extractor_version": record["extractor_version"], "profile": profile,
    })
    table = pq.read_table(path, use_threads=False)
    if not table.schema.equals(schema, check_metadata=True) or any(column.null_count for column in table.columns):
        raise ValueError("The feature artifact does not match its recorded schema.")
    rows = tuple(FeatureRow(key, group, tuple(values)) for key, group, *values in
                 zip(*(column.to_pylist() for column in table.columns)))
    return FeatureBatch(record["source_sha256"], record["format"], record["extractor_version"], profile,
                        columns, rows)


def project_development(store, tenant, record, source, batch):
    path = read_artifact(store, tenant, record["assignments_file_id"], record["assignment_sha256"], "json")
    manifest = load_split(path.read_bytes(), batch, source)
    assignments = {item.cycle_key: item for item in manifest.assignments if item.validation_fold is not None}
    labels = {cycle.source_cycle_key: cycle.source_pump_leakage for cycle in source.cycles
              if cycle.source_cycle_key in assignments}
    rows = [{"cycle": row.cycle_key, "fold": assignments[row.cycle_key].validation_fold,
             "features": row.predictors, "label": labels[row.cycle_key]}
            for row in batch.rows if row.cycle_key in assignments]
    return manifest, rows
