"""Versioned within-cycle predictors from validated native hydraulic signals."""

from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import file_digest, sha256
from math import fsum
from pathlib import Path
from tempfile import TemporaryFile
from typing import Sequence

import numpy as np

from backend.app.archives import EXCHANGE_FORMAT, ArchiveLimits, ParsedArchive, parse_stream
from backend.app.compatibility import CHANNEL_BY_ID, STARTING_SENSOR_IDS, Channel, hydraulic_findings


EXTRACTOR_VERSION = "hydraulic-features-v1"
LOW_MEMORY_PROFILE = "low_memory_v1"
FEATURE_PROFILES = {
    LOW_MEMORY_PROFILE: STARTING_SENSOR_IDS,
    "full_physical_v1": tuple(sensor for sensor in CHANNEL_BY_ID if sensor not in {"CE", "SE", "CP"}),
}
STATISTICS = ("mean", "std", "rms", "min", "max", "range", "q25", "q50", "q75",
              "slope", "peak_frequency", "peak_amplitude")


@dataclass(frozen=True)
class FeatureColumn:
    name: str
    sensor_id: str
    unit: str
    sample_rate_hz: int


@dataclass(frozen=True)
class FeatureRow:
    cycle_key: str
    canonical_group_sha256: str
    predictors: tuple[float, ...]


@dataclass(frozen=True)
class FeatureBatch:
    source_sha256: str
    archive_format: str
    extractor_version: str
    profile: str
    columns: tuple[FeatureColumn, ...]
    rows: tuple[FeatureRow, ...]


@dataclass(frozen=True)
class FeatureSource(ParsedArchive):
    source_sha256: str
    archive_format: str


def feature_columns(profile: str, extractor_version: str = EXTRACTOR_VERSION) -> tuple[FeatureColumn, ...]:
    """Return the exact ordered predictor schema consumed by the split audit."""
    if extractor_version != EXTRACTOR_VERSION or profile not in FEATURE_PROFILES:
        raise ValueError("Unsupported feature profile or extractor version.")
    columns = []
    for sensor_id in FEATURE_PROFILES[profile]:
        channel = CHANNEL_BY_ID[sensor_id]
        for statistic in STATISTICS:
            unit = {"slope": f"{channel.unit}/s", "peak_frequency": "Hz"}.get(statistic, channel.unit)
            columns.append(FeatureColumn(f"{sensor_id}__{statistic}", sensor_id, unit, channel.sample_rate_hz))
    return tuple(columns)


def signal_array(channel: Channel, samples: Sequence[float]) -> np.ndarray:
    if CHANNEL_BY_ID.get(channel.sensor_id) != channel:
        raise ValueError("Feature extraction requires the approved native channel definition.")
    values = np.asarray(samples, dtype=np.float64)
    if values.shape != (channel.samples_per_cycle,) or not np.isfinite(values).all():
        raise ValueError("Feature extraction requires a complete finite native signal.")
    return values


def signal_features(channel: Channel, samples: Sequence[float]) -> tuple[float, ...]:
    """Compute statistics, slope against native seconds and a one-sided FFT peak."""
    values = signal_array(channel, samples)
    return summarize_signal(values, CHANNEL_BY_ID[channel.sensor_id].sample_rate_hz)


def summarize_signal(values: np.ndarray, sample_rate: int) -> tuple[float, ...]:
    minimum, maximum = float(np.min(values)), float(np.max(values))
    spread = maximum - minimum
    if not np.isfinite(spread):
        raise ValueError("The signal has features outside the finite float64 range.")
    # Use native extrema and scale before averaging or squaring.
    scale = max(abs(minimum), abs(maximum))
    if scale == 0:
        return (0.0,) * len(STATISTICS)
    normalized = values / scale
    try:
        mean = fsum(values) / values.size
    except OverflowError:
        # The sum can overflow even when the mean is representable.
        mean = (fsum(normalized) / values.size) * scale
    q25, q50, q75 = map(float, np.quantile(values, (0.25, 0.5, 0.75), method="linear"))
    std = slope = frequency = amplitude = 0.0
    if spread:
        # Remove the native offset before scaling so small variations retain their precision.
        variation = (values - minimum) / spread
        centered = variation - np.mean(variation)
        std = float(np.sqrt(np.mean(centered ** 2))) * spread
        time = (np.arange(values.size) - (values.size - 1) / 2) / sample_rate
        slope = float(np.dot(time, centered) / np.dot(time, time)) * spread
        magnitudes = np.abs(np.fft.rfft(centered))
        peak_bin = int(np.argmax(magnitudes[1:])) + 1
        frequency = peak_bin * sample_rate / values.size
        # An even-length Nyquist bin has no distinct negative-frequency partner.
        factor = 1 if values.size % 2 == 0 and peak_bin == values.size // 2 else 2
        amplitude = (factor * float(magnitudes[peak_bin]) / values.size) * spread
    result = (
        mean, std,
        float(np.sqrt(np.mean(normalized ** 2))) * scale,
        minimum, maximum, spread, q25, q50, q75, slope, frequency, amplitude,
    )
    if not np.isfinite(result).all():
        raise ValueError("The signal has features outside the finite float64 range.")
    return result


def extract_archive_features(
    path: Path, *, archive_format: str = EXCHANGE_FORMAT, profile: str = LOW_MEMORY_PROFILE,
    extractor_version: str = EXTRACTOR_VERSION, limits: ArchiveLimits = ArchiveLimits(),
    scratch_dir: Path | None = None,
) -> tuple[FeatureBatch, FeatureSource]:
    """Read an immutable staged archive. Return predictors and source metadata separately."""
    columns = feature_columns(profile, extractor_version)
    selected = FEATURE_PROFILES[profile]
    summaries: dict[str, dict[str, tuple[float, ...]]] = {}
    fingerprints: dict[str, dict[str, bytes]] = {}

    def collect(cycle_key: str, channel: Channel, samples: tuple[float, ...]) -> None:
        sensor_id = channel.sensor_id
        if sensor_id not in selected:
            return
        values = signal_array(channel, samples)
        summaries.setdefault(cycle_key, {})[sensor_id] = summarize_signal(values, channel.sample_rate_hz)
        if sensor_id in STARTING_SENSOR_IDS:
            # Use canonical big-endian binary64 in native sample order. Normalize signed zero.
            payload = np.where(values == 0, 0.0, values).astype(">f8").tobytes()
            fingerprints.setdefault(cycle_key, {})[sensor_id] = sha256(payload).digest()

    working_file = (
        TemporaryFile(dir=scratch_dir if scratch_dir is not None else path.parent)
        if archive_format == EXCHANGE_FORMAT else nullcontext()
    )
    with working_file as scratch, path.open("rb") as source:
        metadata = parse_stream(source, archive_format, limits, on_signal=collect, scratch=scratch)
        source.seek(0)
        source_hash = file_digest(source, "sha256").hexdigest()
    findings = hydraulic_findings(metadata.schema, selected)
    if findings:
        raise ValueError("The archive is missing channels required by the requested feature profile.")
    rows = tuple(
        FeatureRow(
            key,
            sha256(b"hydraulic-cycle-v1/anchors-v1\0" +
                   b"".join(fingerprints[key][sensor] for sensor in STARTING_SENSOR_IDS)).hexdigest(),
            tuple(value for sensor in selected for value in summaries[key][sensor]),
        )
        for key in sorted(summaries)
    )
    batch = FeatureBatch(source_hash, archive_format, extractor_version, profile, columns, rows)
    source_metadata = FeatureSource(
        metadata.schema, metadata.provenance, metadata.domain_notes, metadata.cycles, source_hash, archive_format,
    )
    return batch, source_metadata
