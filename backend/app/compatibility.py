"""Hydraulic v1 channel definitions and structural model compatibility."""

from dataclasses import dataclass
from decimal import Decimal


SCHEMA_KEY = "hydraulic-cycle-v1"
SCHEMA_VERSION = 1
DURATION_SECONDS = 60


@dataclass(frozen=True)
class Channel:
    sensor_id: str
    unit: str
    sample_rate_hz: int | Decimal
    samples_per_cycle: int


# Native units and rates documented by UCI dataset 447.
NATIVE_CHANNELS = tuple(
    Channel(sensor_id, unit, rate, DURATION_SECONDS * rate)
    for names, unit, rate in (
        ("PS1 PS2 PS3 PS4 PS5 PS6", "bar", 100),
        ("EPS1", "W", 100),
        ("FS1 FS2", "l/min", 10),
        ("TS1 TS2 TS3 TS4", "\N{DEGREE SIGN}C", 1),
        ("VS1", "mm/s", 1),
        ("CE SE", "%", 1),
        ("CP", "kW", 1),
    )
    for sensor_id in names.split()
)
CHANNEL_BY_ID = {channel.sensor_id: channel for channel in NATIVE_CHANNELS}
STARTING_SENSOR_IDS = ("PS1", "PS3", "EPS1", "FS1", "TS1")


@dataclass(frozen=True)
class SensorSchema:
    schema_key: str
    schema_version: int
    duration_seconds: int | Decimal
    channels: tuple[Channel, ...]


STARTING_PROFILE = SensorSchema(
    SCHEMA_KEY, SCHEMA_VERSION, DURATION_SECONDS,
    tuple(CHANNEL_BY_ID[sensor_id] for sensor_id in STARTING_SENSOR_IDS),
)


@dataclass(frozen=True)
class Finding:
    code: str
    message: str
    severity: str = "error"
    cycle_key: str | None = None
    sensor_id: str | None = None


def hydraulic_findings(schema: SensorSchema, required_sensor_ids: tuple[str, ...] = ()) -> tuple[Finding, ...]:
    """Match every required channel by name, permitting approved extra channels."""
    findings = []
    if (schema.schema_key, schema.schema_version) != (SCHEMA_KEY, SCHEMA_VERSION):
        findings.append(Finding("SCHEMA_MISMATCH", "The schema key or version does not match."))
    if schema.duration_seconds != DURATION_SECONDS:
        findings.append(Finding("DURATION_MISMATCH", f"Expected {DURATION_SECONDS} seconds per cycle."))

    observed = set()
    for channel in schema.channels:
        sensor_id = channel.sensor_id
        if sensor_id not in CHANNEL_BY_ID:
            findings.append(Finding("UNKNOWN_CHANNEL", "The channel is not part of hydraulic-cycle-v1.",
                                    sensor_id=sensor_id))
            continue
        if sensor_id in observed:
            findings.append(Finding("DUPLICATE_CHANNEL", "The channel occurs more than once.", sensor_id=sensor_id))
            continue
        observed.add(sensor_id)
        findings.extend(channel_findings(channel, CHANNEL_BY_ID[sensor_id]))

    for sensor_id in required_sensor_ids:
        if sensor_id not in observed:
            findings.append(Finding("MISSING_CHANNEL", "A required channel is missing.", sensor_id=sensor_id))
    return tuple(findings)


def channel_findings(actual: Channel, expected: Channel) -> tuple[Finding, ...]:
    findings = []
    for name, code, message in (
        ("unit", "UNIT_MISMATCH", f"Expected native unit {expected.unit}."),
        ("sample_rate_hz", "RATE_MISMATCH", f"Expected native rate {expected.sample_rate_hz} Hz."),
        ("samples_per_cycle", "SAMPLE_COUNT_MISMATCH", f"Expected {expected.samples_per_cycle} samples per cycle."),
    ):
        if getattr(actual, name) != getattr(expected, name):
            findings.append(Finding(code, message, sensor_id=expected.sensor_id))
    return tuple(findings)


@dataclass(frozen=True)
class CompatibilityReport:
    schema_compatible: bool
    validated_domain: bool
    required_channels: tuple[Channel, ...]
    findings: tuple[Finding, ...]
    scope_warning: str


def assess_compatibility(
    actual: SensorSchema,
    required: SensorSchema,
    *,
    extractor_version: str,
    required_extractor_version: str,
    provenance: str,
) -> CompatibilityReport:
    """Check parsed input against a model's schema and exact extractor version."""
    findings = hydraulic_findings(required)
    if not required.channels:
        findings += (Finding("EMPTY_MODEL_CHANNELS", "The model must specify its required channels."),)
    if not findings:
        findings = hydraulic_findings(actual, tuple(channel.sensor_id for channel in required.channels))
    if not extractor_version or extractor_version != required_extractor_version:
        findings += (Finding("EXTRACTOR_MISMATCH", "The feature extractor version does not match the model."),)

    warning = "This input is outside the model's verified physical domain."
    if provenance == "synthetic_demo":
        warning = "Synthetic input is for simulation only."
    return CompatibilityReport(not findings, False, required.channels, findings, warning)
