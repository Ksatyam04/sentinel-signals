"""Validate local hydraulic archives without extraction or database access."""

import csv
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from io import BufferedReader
import json
import math
from pathlib import Path
import re
import stat
from struct import Struct
from typing import BinaryIO, Callable, Iterator, NoReturn
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from backend.app.compatibility import (
    CHANNEL_BY_ID,
    DURATION_SECONDS,
    SCHEMA_KEY,
    SCHEMA_VERSION,
    STARTING_SENSOR_IDS,
    Channel,
    Finding,
    SensorSchema,
    hydraulic_findings,
)


EXCHANGE_FORMAT = "sentinel_long_csv_zip"
MATRIX_FORMAT = "uci447_zip"
SYNTHETIC_PROVENANCE = "synthetic_demo"
USER_PROVENANCE = "user_declared"

EXCHANGE_MEMBERS = {"manifest.json", "samples.csv", "labels.csv"}
MATRIX_MEMBERS = {"profile.txt", *(f"{sensor_id}.txt" for sensor_id in CHANNEL_BY_ID)}
MANIFEST_KEYS = {"schema_key", "schema_version", "duration_seconds", "channels", "provenance", "domain_notes"}
CHANNEL_KEYS = {"sensor_id", "unit", "sample_rate_hz", "samples_per_cycle"}
SAMPLE_HEADER = ("cycle_id", "sensor_id", "sample_index", "value")
LABEL_HEADER = ("cycle_id", "pump_leakage")
PROFILE_VALUES = (("3", "20", "100"), ("100", "90", "80", "73"), ("0", "1", "2"),
                  ("130", "115", "100", "90"), ("0", "1"))

SAFE_CYCLE_KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
SAMPLE_INDEX = re.compile(r"0|[1-9][0-9]{0,8}")
SAMPLE_VALUE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
EOCD = Struct("<4s4H2LH")
SAMPLE_BYTES = Struct("<d")
EOCD_SIGNATURE = b"PK\x05\x06"
ZIP64_LOCATOR = b"PK\x06\x07"
MANIFEST_BYTES = 64 * 1024
CSV_LINE_BYTES = 4096
MATRIX_LINE_BYTES = 512 * 1024
SignalSink = Callable[[str, Channel, tuple[float, ...]], None]


@dataclass(frozen=True)
class ArchiveLimits:
    max_archive_bytes: int = 100 * 1024 * 1024
    max_expanded_bytes: int = 2 * 1024 * 1024 * 1024
    max_compression_ratio: int = 200
    max_rows: int = 100_000_000
    max_cycles: int = 2500

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 1 for value in vars(self).values()):
            raise ValueError("Archive limits must be positive integers.")


@dataclass(frozen=True)
class UciCycleMetadata:
    cooler_condition_percent: int
    valve_condition_percent: int
    accumulator_pressure_bar: int
    stability_flag: int


@dataclass(frozen=True)
class ParsedCycle:
    source_cycle_key: str
    source_pump_leakage: int | None = None
    uci_metadata: UciCycleMetadata | None = None


@dataclass(frozen=True)
class ParsedArchive:
    schema: SensorSchema
    provenance: str
    domain_notes: str
    cycles: tuple[ParsedCycle, ...]


class ArchiveRejected(ValueError):
    """Input rejection carrying safe, structured findings for the validation job."""

    def __init__(self, findings: tuple[Finding, ...]):
        self.findings = findings
        super().__init__(" ".join(f"{finding.code}: {finding.message}" for finding in findings))


def reject(code: str, message: str, *, cycle_key: str | None = None, sensor_id: str | None = None) -> NoReturn:
    raise ArchiveRejected((Finding(code, message, cycle_key=cycle_key, sensor_id=sensor_id),))


@dataclass
class ParseBudget:
    limits: ArchiveLimits
    expanded_bytes: int = 0
    rows: int = 0

    def consume_bytes(self, count: int) -> None:
        self.expanded_bytes += count
        if self.expanded_bytes > self.limits.max_expanded_bytes:
            reject("EXPANDED_SIZE_LIMIT", "The archive exceeds the expanded byte limit.")

    def consume_rows(self, count: int = 1) -> None:
        self.rows += count
        if self.rows > self.limits.max_rows:
            reject("ROW_LIMIT", "The archive exceeds the sample and label record limit.")

    def check_cycles(self, count: int) -> None:
        if count > self.limits.max_cycles:
            reject("CYCLE_LIMIT", "The archive exceeds the cycle limit.")


def parse_archive(
    path: Path, *, archive_format: str = EXCHANGE_FORMAT, limits: ArchiveLimits = ArchiveLimits(),
) -> ParsedArchive:
    """Validate a staged, immutable local ZIP and return native schema and cycle metadata.

    Structural or content errors reject the entire archive. Filesystem errors propagate
    so a caller can distinguish technical failures from invalid input.
    """
    if archive_format not in (EXCHANGE_FORMAT, MATRIX_FORMAT):
        reject("UNSUPPORTED_FORMAT", "Select an exchange or flat hydraulic matrix ZIP.")
    with path.open("rb") as source:
        return parse_stream(source, archive_format, limits)


def parse_stream(
    source: BinaryIO, archive_format: str, limits: ArchiveLimits,
    *, on_signal: SignalSink | None = None, scratch: BinaryIO | None = None, signal_cycle: str | None = None,
) -> ParsedArchive:
    """Optionally deliver complete native signals by cycle and channel."""
    if archive_format not in (EXCHANGE_FORMAT, MATRIX_FORMAT):
        reject("UNSUPPORTED_FORMAT", "Select an exchange or flat hydraulic matrix ZIP.")
    if archive_format == EXCHANGE_FORMAT and on_signal is not None and scratch is None:
        raise ValueError("Exchange signal reading requires an empty seekable scratch file.")

    budget = ParseBudget(limits)
    try:
        member_count, directory_start = preflight_zip(source, limits)
        with ZipFile(source) as archive:
            validate_members(archive, archive_format, limits, member_count, directory_start)
            if archive_format == EXCHANGE_FORMAT:
                return parse_exchange(archive, budget, on_signal, scratch, signal_cycle)
            return parse_matrices(archive, budget, on_signal, signal_cycle)
    except (BadZipFile, EOFError, UnicodeError, zlib.error):
        reject("INVALID_ARCHIVE", "The ZIP or its text content is malformed or unreadable.")
    except NotImplementedError:
        reject("UNSUPPORTED_ZIP", "The ZIP uses an unsupported feature or version.")


def preflight_zip(source: BinaryIO, limits: ArchiveLimits) -> tuple[int, int]:
    size = source.seek(0, 2)
    if size > limits.max_archive_bytes:
        reject("ARCHIVE_SIZE_LIMIT", "The ZIP exceeds the compressed byte limit.")

    # Cap the central directory before ZipFile constructs a ZipInfo for every entry.
    tail_size = min(size, EOCD.size + 65535 + 20)
    source.seek(size - tail_size)
    tail = source.read(tail_size)
    offset = tail.rfind(EOCD_SIGNATURE)
    if offset < 0 or offset + EOCD.size > len(tail):
        reject("INVALID_ARCHIVE", "A complete ZIP directory record is required.")
    _, disk, directory_disk, disk_count, count, directory_size, start, comment = EOCD.unpack_from(tail, offset)
    has_zip64 = offset >= 20 and tail[offset - 20:offset - 16] == ZIP64_LOCATOR
    if disk or directory_disk or disk_count != count or has_zip64:
        reject("UNSUPPORTED_ZIP", "Use a single-volume ZIP with a standard central directory.")
    if count > len(MATRIX_MEMBERS) or directory_size > 64 * 1024:
        reject("ZIP_DIRECTORY_LIMIT", "The ZIP directory exceeds the archive member limits.")
    if (offset + EOCD.size + comment != len(tail)
            or start + directory_size != size - tail_size + offset):
        reject("INVALID_ARCHIVE", "The ZIP directory has inconsistent bounds.")
    return count, start


def validate_members(archive: ZipFile, archive_format: str, limits: ArchiveLimits,
                     member_count: int, directory_start: int) -> None:
    allowed = EXCHANGE_MEMBERS if archive_format == EXCHANGE_FORMAT else MATRIX_MEMBERS
    required = {"manifest.json", "samples.csv"} if archive_format == EXCHANGE_FORMAT else {
        "profile.txt", *(f"{sensor_id}.txt" for sensor_id in STARTING_SENSOR_IDS)
    }
    members = archive.infolist()
    offsets = {info.header_offset for info in members}
    if (len(members) != member_count or len(offsets) != member_count
            or offsets and (min(offsets) != 0 or max(offsets) >= directory_start)):
        reject("INVALID_ARCHIVE", "The ZIP directory has inconsistent member locations.")

    seen = set()
    expanded = 0
    for info in members:
        name = info.orig_filename
        if name != info.filename or name in {"", ".", ".."} or any(character in name for character in ("/", "\\", ":", "\0")):
            reject("UNSAFE_MEMBER_PATH", "ZIP members must use flat, safe filenames.")
        if name not in allowed:
            reject("UNEXPECTED_MEMBER", "The ZIP contains a file outside the selected format.")
        if name in seen:
            reject("DUPLICATE_MEMBER", "The ZIP contains a duplicate member name.")
        seen.add(name)
        file_type = stat.S_IFMT(info.external_attr >> 16)
        if file_type not in (0, stat.S_IFREG) or info.external_attr & (0x10 | 0x400):
            reject("UNSAFE_MEMBER_TYPE", "Only regular files are allowed in the ZIP.")
        if info.flag_bits & (0x01 | 0x20 | 0x40) or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            reject("UNSUPPORTED_MEMBER", "Only unencrypted stored or deflated files are supported.")
        if info.volume or info.compress_type == ZIP_STORED and info.file_size != info.compress_size:
            reject("INVALID_ARCHIVE", "The ZIP contains inconsistent member metadata.")
        expanded += info.file_size
        if expanded > limits.max_expanded_bytes:
            reject("EXPANDED_SIZE_LIMIT", "The archive exceeds the expanded byte limit.")
        if info.file_size > max(1, info.compress_size) * limits.max_compression_ratio:
            reject("COMPRESSION_RATIO_LIMIT", "A ZIP member exceeds the compression ratio limit.")
    missing = sorted(required - seen)
    if missing:
        reject("MISSING_MEMBER", f"The archive is missing {', '.join(missing)}.")


def text_lines(archive: ZipFile, name: str, budget: ParseBudget, line_limit: int) -> Iterator[str]:
    info = archive.getinfo(name)
    consumed = 0
    with BufferedReader(archive.open(info)) as stream:
        while line := stream.readline(line_limit + 1):
            consumed += len(line)
            budget.consume_bytes(len(line))
            if len(line) > line_limit:
                reject("LINE_SIZE_LIMIT", "A text record exceeds its byte limit.")
            yield line.decode("utf-8")
    if consumed != info.file_size:
        reject("INVALID_ARCHIVE", "A ZIP member length differs from its declaration.")


def distinct_json_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = {}
    for key, value in pairs:
        if key in fields:
            reject("DUPLICATE_MANIFEST_FIELD", "A JSON field occurs more than once.")
        fields[key] = value
    return fields


def invalid_json_constant(_: str) -> NoReturn:
    reject("INVALID_MANIFEST", "Use finite JSON numbers in the manifest.")


def read_manifest(archive: ZipFile, budget: ParseBudget) -> tuple[SensorSchema, str, str]:
    info = archive.getinfo("manifest.json")
    if info.file_size > MANIFEST_BYTES:
        reject("MANIFEST_SIZE_LIMIT", "The manifest exceeds its byte limit.")
    with archive.open(info) as stream:
        body = stream.read(MANIFEST_BYTES + 1)
    budget.consume_bytes(len(body))
    if len(body) != info.file_size:
        reject("INVALID_ARCHIVE", "The manifest length differs from its declaration.")
    try:
        manifest = json.loads(body.decode("utf-8"), object_pairs_hook=distinct_json_fields,
                              parse_float=Decimal, parse_constant=invalid_json_constant)
    except ArchiveRejected:
        raise
    except (ValueError, DecimalException, RecursionError):
        reject("INVALID_MANIFEST", "The manifest must be a UTF-8 JSON object.")

    if not isinstance(manifest, dict) or manifest.keys() != MANIFEST_KEYS:
        reject("INVALID_MANIFEST", "The manifest must contain exactly the hydraulic exchange fields.")
    provenance = manifest["provenance"]
    if provenance not in (USER_PROVENANCE, SYNTHETIC_PROVENANCE):
        reject("INVALID_PROVENANCE", "Exchange archives can declare user or synthetic provenance only.")
    notes = manifest["domain_notes"]
    if not isinstance(notes, str) or len(notes) > 2000 or re.search(r"[\x00\ud800-\udfff]", notes):
        reject("INVALID_MANIFEST", "Domain notes must be valid text up to 2000 characters.")
    if not isinstance(manifest["schema_key"], str) or type(manifest["schema_version"]) is not int:
        reject("INVALID_MANIFEST", "The schema key must be text and its version an integer.")
    if type(manifest["duration_seconds"]) not in (int, Decimal):
        reject("INVALID_MANIFEST", "Cycle duration must be a number.")

    declared = manifest["channels"]
    if not isinstance(declared, list) or len(declared) > len(CHANNEL_BY_ID):
        reject("INVALID_MANIFEST", "Supply a bounded array of channel declarations.")
    schema = SensorSchema(manifest["schema_key"], manifest["schema_version"], manifest["duration_seconds"],
                          tuple(read_channel(channel) for channel in declared))
    findings = hydraulic_findings(schema, STARTING_SENSOR_IDS)
    if findings:
        raise ArchiveRejected(findings)
    native_schema = SensorSchema(SCHEMA_KEY, SCHEMA_VERSION, DURATION_SECONDS,
                                 tuple(CHANNEL_BY_ID[channel.sensor_id] for channel in schema.channels))
    return native_schema, provenance, notes


def read_channel(channel: object) -> Channel:
    if (not isinstance(channel, dict) or channel.keys() != CHANNEL_KEYS
            or not isinstance(channel["sensor_id"], str) or not isinstance(channel["unit"], str)
            or type(channel["sample_rate_hz"]) not in (int, Decimal)
            or type(channel["samples_per_cycle"]) is not int):
        reject("INVALID_CHANNEL", "A channel needs a name, unit, numeric rate and integer sample count.")
    return Channel(**channel)


def csv_rows(archive: ZipFile, name: str, header: tuple[str, ...], budget: ParseBudget) -> Iterator[list[str]]:
    lines = text_lines(archive, name, budget, CSV_LINE_BYTES)
    try:
        if tuple(next(csv.reader([next(lines, "")], strict=True))) != header:
            reject("INVALID_CSV_HEADER", f"The {name} header must be {','.join(header)}.")
        for line in lines:
            budget.consume_rows()
            row = next(csv.reader([line], strict=True))
            if len(row) != len(header):
                reject("INVALID_CSV_ROW", f"A {name} record has the wrong number of fields.")
            yield row
    except csv.Error:
        reject("INVALID_CSV_ROW", f"The {name} file contains a malformed CSV record.")
    finally:
        lines.close()


def finite_sample(value: str) -> bool:
    return len(value) <= 64 and SAMPLE_VALUE.fullmatch(value) is not None and math.isfinite(float(value))


@dataclass
class SampleCoverage:
    seen: bytearray
    count: int = 0

    def add(self, index: int) -> bool:
        byte, bit = divmod(index, 8)
        flag = 1 << bit
        if self.seen[byte] & flag:
            return False
        self.seen[byte] |= flag
        self.count += 1
        return True


def parse_exchange(
    archive: ZipFile, budget: ParseBudget, on_signal: SignalSink | None, scratch: BinaryIO | None,
    signal_cycle: str | None,
) -> ParsedArchive:
    schema, provenance, notes = read_manifest(archive, budget)
    sample_counts = {channel.sensor_id: channel.samples_per_cycle for channel in schema.channels}
    cycles: dict[str, dict[str, SampleCoverage]] = {}
    offsets: dict[tuple[str, str], int] = {}
    next_offset = 0
    for cycle_key, sensor_id, raw_index, value in csv_rows(archive, "samples.csv", SAMPLE_HEADER, budget):
        if not SAFE_CYCLE_KEY.fullmatch(cycle_key):
            reject("INVALID_CYCLE_KEY", "Cycle IDs must use a bounded identifier of letters, digits, dots, dashes or underscores.")
        expected = sample_counts.get(sensor_id)
        if expected is None:
            reject("UNDECLARED_CHANNEL", "A sample uses an undeclared channel.", cycle_key=cycle_key)
        index = int(raw_index) if SAMPLE_INDEX.fullmatch(raw_index) else expected
        if index >= expected:
            reject("INVALID_SAMPLE_INDEX", "Sample index is outside the declared native range.",
                   cycle_key=cycle_key, sensor_id=sensor_id)
        if not finite_sample(value):
            reject("INVALID_SAMPLE_VALUE", "Sample values must be finite decimal numbers.",
                   cycle_key=cycle_key, sensor_id=sensor_id)
        if cycle_key not in cycles:
            budget.check_cycles(len(cycles) + 1)
            cycles[cycle_key] = {}
        channels = cycles[cycle_key]
        if sensor_id not in channels:
            channels[sensor_id] = SampleCoverage(bytearray((expected + 7) // 8))
        if not channels[sensor_id].add(index):
            reject("DUPLICATE_SAMPLE_INDEX", "A sample index occurs more than once for this cycle and channel.",
                   cycle_key=cycle_key, sensor_id=sensor_id)
        if on_signal is not None and scratch is not None and (signal_cycle is None or cycle_key == signal_cycle):
            key = (cycle_key, sensor_id)
            if key not in offsets:
                offsets[key] = next_offset
                next_offset += expected * SAMPLE_BYTES.size
            offset = offsets[key] + index * SAMPLE_BYTES.size
            if scratch.tell() != offset:
                scratch.seek(offset)
            scratch.write(SAMPLE_BYTES.pack(float(value)))

    if not cycles:
        reject("EMPTY_DATASET", "Supply at least one complete cycle.")
    for cycle_key, channels in cycles.items():
        for sensor_id, expected in sample_counts.items():
            coverage = channels.get(sensor_id)
            if coverage is None or coverage.count != expected:
                reject("INCOMPLETE_CYCLE", f"The cycle must contain all {expected} native samples for this channel.",
                       cycle_key=cycle_key, sensor_id=sensor_id)

    labels = {}
    if "labels.csv" in archive.namelist():
        for cycle_key, label in csv_rows(archive, "labels.csv", LABEL_HEADER, budget):
            if cycle_key not in cycles:
                reject("UNKNOWN_LABEL_CYCLE", "A label refers to a cycle absent from samples.csv.")
            if cycle_key in labels or label not in PROFILE_VALUES[2]:
                reject("INVALID_LABEL", "A cycle can have at most one source label in {0, 1, 2}.", cycle_key=cycle_key)
            labels[cycle_key] = int(label)
    if on_signal is not None and scratch is not None:
        # Preserve cycle and schema order independently of the order of uploaded rows.
        for cycle_key in cycles:
            if signal_cycle is not None and cycle_key != signal_cycle:
                continue
            for channel in schema.channels:
                scratch.seek(offsets[cycle_key, channel.sensor_id])
                layout = Struct(f"<{channel.samples_per_cycle}d")
                on_signal(cycle_key, channel, layout.unpack(scratch.read(layout.size)))
    return ParsedArchive(schema, provenance, notes,
                         tuple(ParsedCycle(cycle_key, labels.get(cycle_key)) for cycle_key in cycles))


def parse_matrices(
    archive: ZipFile, budget: ParseBudget, on_signal: SignalSink | None, signal_cycle: str | None,
) -> ParsedArchive:
    cycles = []
    for number, line in enumerate(text_lines(archive, "profile.txt", budget, CSV_LINE_BYTES), 1):
        budget.check_cycles(number)
        budget.consume_rows()
        cycle_key = str(number)
        fields = line.rstrip("\r\n").split("\t")
        if len(fields) != len(PROFILE_VALUES) or any(value not in allowed for value, allowed in zip(fields, PROFILE_VALUES)):
            reject("INVALID_PROFILE_ROW", "profile.txt must contain five supported condition codes.", cycle_key=cycle_key)
        cooler, valve, pump, accumulator, stability = map(int, fields)
        cycles.append(ParsedCycle(cycle_key, pump, UciCycleMetadata(cooler, valve, accumulator, stability)))

    if not cycles:
        reject("EMPTY_DATASET", "Supply at least one complete cycle.")
    members = set(archive.namelist())
    channels = tuple(channel for channel in CHANNEL_BY_ID.values() if f"{channel.sensor_id}.txt" in members)
    for channel in channels:
        validate_matrix(archive, budget, channel, len(cycles), on_signal, signal_cycle)
    schema = SensorSchema(SCHEMA_KEY, SCHEMA_VERSION, DURATION_SECONDS, channels)
    provenance = SYNTHETIC_PROVENANCE if archive.comment == SYNTHETIC_PROVENANCE.encode("ascii") else USER_PROVENANCE
    return ParsedArchive(schema, provenance, "", tuple(cycles))


def validate_matrix(
    archive: ZipFile, budget: ParseBudget, channel: Channel, cycle_count: int, on_signal: SignalSink | None,
    signal_cycle: str | None,
) -> None:
    number = 0
    sensor_id = channel.sensor_id
    for number, line in enumerate(text_lines(archive, f"{sensor_id}.txt", budget, MATRIX_LINE_BYTES), 1):
        if number > cycle_count:
            reject("MATRIX_CYCLE_COUNT", "The matrix contains more rows than profile.txt.", sensor_id=sensor_id)
        samples = line.rstrip("\r\n").split("\t")
        if len(samples) != channel.samples_per_cycle:
            reject("SAMPLE_COUNT_MISMATCH", f"Expected {channel.samples_per_cycle} samples per cycle.",
                   cycle_key=str(number), sensor_id=sensor_id)
        budget.consume_rows(len(samples))
        if not all(finite_sample(sample) for sample in samples):
            reject("INVALID_SAMPLE_VALUE", "Sample values must be finite decimal numbers.",
                   cycle_key=str(number), sensor_id=sensor_id)
        if on_signal is not None and (signal_cycle is None or str(number) == signal_cycle):
            on_signal(str(number), channel, tuple(map(float, samples)))
    if number != cycle_count:
        reject("MATRIX_CYCLE_COUNT", "The matrix contains fewer rows than profile.txt.",
               cycle_key=str(number + 1), sensor_id=sensor_id)
