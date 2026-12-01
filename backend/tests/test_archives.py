from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import warnings
from zipfile import ZipFile, ZipInfo

from backend.app.archives import ArchiveLimits, ArchiveRejected, MATRIX_FORMAT, parse_archive
from backend.app.compatibility import Channel, STARTING_PROFILE, assess_compatibility
from data.fixtures.synthetic_archives import exchange_manifest, exchange_members, matrix_members, write_synthetic_zip


class SyntheticArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        logs = Path(__file__).resolve().parents[2] / "logs"
        logs.mkdir(exist_ok=True)
        cls.directory = Path(cls.enterClassContext(TemporaryDirectory(dir=logs, prefix="synthetic-archives-")))
        cls.exchange = exchange_members()
        cls.matrices = matrix_members()

    def fixture(self, members):
        path = write_synthetic_zip(self.directory / "synthetic-fixture.zip", members)
        with ZipFile(path) as archive:
            self.assertEqual(archive.comment, b"synthetic_demo")
        return path

    def assert_rejected(self, members, code, **options):
        path = self.fixture(members)
        with self.assertRaises(ArchiveRejected) as raised:
            parse_archive(path, **options)
        findings = [finding for finding in raised.exception.findings if finding.code == code]
        self.assertEqual(len(findings), 1, str(raised.exception))
        return findings[0]

    def test_valid_exchange_accepts_native_samples_with_no_db_or_subprocess(self):
        path = self.fixture(self.exchange)
        with (
            patch.dict(os.environ, clear=True),
            patch("socket.socket", side_effect=AssertionError("network access")),
            patch("subprocess.Popen", side_effect=AssertionError("subprocess access")),
        ):
            parsed = parse_archive(path)
        self.assertEqual(parsed.schema.schema_key, "hydraulic-cycle-v1")
        self.assertEqual(parsed.schema.schema_version, 1)
        self.assertEqual(parsed.schema.duration_seconds, 60)
        self.assertEqual(parsed.schema.channels, (
            Channel("PS1", "bar", 100, 6000), Channel("PS3", "bar", 100, 6000),
            Channel("EPS1", "W", 100, 6000), Channel("FS1", "l/min", 10, 600),
            Channel("TS1", "\N{DEGREE SIGN}C", 1, 60),
        ))
        self.assertEqual(parsed.provenance, "synthetic_demo")
        self.assertEqual([(cycle.source_cycle_key, cycle.source_pump_leakage) for cycle in parsed.cycles],
                         [("synthetic-1", 0)])
        self.assertEqual(len(self.exchange["samples.csv"].splitlines()) - 1, 18660)

    def test_exchange_accepts_interleaved_records_and_optional_labels(self):
        members = exchange_members(cycle_count=2)
        header, *records = members["samples.csv"].splitlines(keepends=True)
        halfway = len(records) // 2
        rows = (row for pair in zip(reversed(records[halfway:]), records[:halfway]) for row in pair)
        members["samples.csv"] = header + "".join(rows)
        members.pop("labels.csv")
        parsed = parse_archive(self.fixture(members))
        self.assertEqual([cycle.source_cycle_key for cycle in parsed.cycles], ["synthetic-2", "synthetic-1"])
        self.assertTrue(all(cycle.source_pump_leakage is None for cycle in parsed.cycles))

    def test_incompatible_manifest_values_reject_before_samples_are_read(self):
        for field, value, code in (
            ("sample_rate_hz", 99, "RATE_MISMATCH"), ("unit", "Pa", "UNIT_MISMATCH"),
            ("samples_per_cycle", 5999, "SAMPLE_COUNT_MISMATCH"),
            ("sensor_id", "UNKNOWN", "UNKNOWN_CHANNEL"), ("sensor_id", "PS3", "DUPLICATE_CHANNEL"),
            ("sample_rate_hz", True, "INVALID_CHANNEL"),
        ):
            with self.subTest(field=field, value=value):
                manifest = exchange_manifest()
                manifest["channels"][0][field] = value
                self.assert_rejected({**self.exchange, "manifest.json": json.dumps(manifest), "samples.csv": ""}, code)
        for field, value, code in (
            ("duration_seconds", 59, "DURATION_MISMATCH"), ("schema_version", 2, "SCHEMA_MISMATCH"),
            ("provenance", "reference_uci447", "INVALID_PROVENANCE"),
        ):
            with self.subTest(field=field):
                manifest = {**exchange_manifest(), field: value}
                self.assert_rejected({**self.exchange, "manifest.json": json.dumps(manifest)}, code)
        manifest = exchange_manifest()
        manifest["channels"].pop()
        finding = self.assert_rejected({**self.exchange, "manifest.json": json.dumps(manifest)}, "MISSING_CHANNEL")
        self.assertEqual(finding.sensor_id, "TS1")

    def test_malformed_manifest_and_oversized_manifest_are_rejected(self):
        manifest = self.exchange["manifest.json"]
        for data, code in (
            (manifest.replace('"schema_version": 1', '"schema_version": 1, "schema_version": 1'),
             "DUPLICATE_MANIFEST_FIELD"),
            (manifest.replace('"duration_seconds": 60', '"duration_seconds": 60.00000000000000001'),
             "DURATION_MISMATCH"),
            (manifest.replace('"duration_seconds": 60', '"duration_seconds": NaN'), "INVALID_MANIFEST"),
            ("{" + " " * 65536, "MANIFEST_SIZE_LIMIT"),
            (b"\xff", "INVALID_MANIFEST"),
        ):
            with self.subTest(code=code):
                self.assert_rejected({**self.exchange, "manifest.json": data}, code,
                                     limits=ArchiveLimits(max_compression_ratio=2000))

    def test_invalid_records_keep_cycle_and_sensor_context_when_known(self):
        header, first, rest = self.exchange["samples.csv"].split("\n", 2)
        for replacement, code in (
            ("", "INCOMPLETE_CYCLE"), (first + "\n" + first + "\n", "DUPLICATE_SAMPLE_INDEX"),
            ("synthetic-1,PS1,6000,1.0\n", "INVALID_SAMPLE_INDEX"),
            ("synthetic-1,PS1,0,NaN\n", "INVALID_SAMPLE_VALUE"),
            ("synthetic-1,PS1,0,1e400\n", "INVALID_SAMPLE_VALUE"),
            ("synthetic-1,PS1,0," + "1" * 4096 + "\n", "LINE_SIZE_LIMIT"),
            ("synthetic-1,UNKNOWN,0,1.0\n", "UNDECLARED_CHANNEL"),
            ("synthetic-1,PS1,0,\"open quote\n", "INVALID_CSV_ROW"),
        ):
            with self.subTest(code=code):
                finding = self.assert_rejected({**self.exchange, "samples.csv": header + "\n" + replacement + rest}, code)
                if code in {"INCOMPLETE_CYCLE", "DUPLICATE_SAMPLE_INDEX", "INVALID_SAMPLE_INDEX", "INVALID_SAMPLE_VALUE"}:
                    self.assertEqual((finding.cycle_key, finding.sensor_id), ("synthetic-1", "PS1"))

    def test_labels_are_constrained_to_present_cycles_and_the_focus_target(self):
        header = "cycle_id,pump_leakage\n"
        for rows, code in (
            ("synthetic-1,3\n", "INVALID_LABEL"), ("synthetic-unknown,1\n", "UNKNOWN_LABEL_CYCLE"),
            ("synthetic-1,0\nsynthetic-1,1\n", "INVALID_LABEL"),
            ("cycle_id,pump_leakage,stability\nsynthetic-1,1,1\n", "INVALID_CSV_HEADER"),
        ):
            with self.subTest(code=code):
                labels = rows if code == "INVALID_CSV_HEADER" else header + rows
                self.assert_rejected({**self.exchange, "labels.csv": labels}, code)

    def test_traversal_nonregular_duplicate_and_extra_members_are_rejected(self):
        link = ZipInfo("labels.csv")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name, code in (
            ("../synthetic-outside.csv", "UNSAFE_MEMBER_PATH"), ("..\\synthetic-outside.csv", "UNSAFE_MEMBER_PATH"),
            ("/synthetic.csv", "UNSAFE_MEMBER_PATH"), ("C:synthetic.csv", "UNSAFE_MEMBER_PATH"),
            ("samples.csv:synthetic", "UNSAFE_MEMBER_PATH"), ("synthetic.zip", "UNEXPECTED_MEMBER"),
            ("synthetic.exe", "UNEXPECTED_MEMBER"),
        ):
            with self.subTest(name=name):
                self.assert_rejected({**self.exchange, name: "synthetic"}, code)
        members = {name: body for name, body in self.exchange.items() if name != "labels.csv"}
        self.assert_rejected({**members, link: "synthetic-target"}, "UNSAFE_MEMBER_TYPE")
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Duplicate name:", category=UserWarning)
            self.assert_rejected({**members, ZipInfo("samples.csv"): "synthetic"}, "DUPLICATE_MEMBER")
        self.assertEqual(list(self.directory.iterdir()), [self.directory / "synthetic-fixture.zip"])

    def test_archive_limits_reject_compressed_expanded_ratio_row_and_cycle_excess(self):
        for limits, code in (
            (ArchiveLimits(max_archive_bytes=1), "ARCHIVE_SIZE_LIMIT"),
            (ArchiveLimits(max_expanded_bytes=512), "EXPANDED_SIZE_LIMIT"),
            (ArchiveLimits(max_compression_ratio=2), "COMPRESSION_RATIO_LIMIT"),
            (ArchiveLimits(max_rows=5), "ROW_LIMIT"),
            (ArchiveLimits(max_cycles=1), "CYCLE_LIMIT"),
        ):
            with self.subTest(code=code):
                members = exchange_members(cycle_count=2) if code == "CYCLE_LIMIT" else self.exchange
                self.assert_rejected(members, code, limits=limits)

    def test_malformed_zip_is_a_structured_rejection(self):
        path = self.fixture(self.exchange)
        path.write_bytes(path.read_bytes()[:-20])
        with self.assertRaises(ArchiveRejected) as raised:
            parse_archive(path)
        self.assertEqual(raised.exception.findings[0].code, "INVALID_ARCHIVE")

    def test_valid_matrices_preserve_row_identity_and_separate_component_metadata(self):
        parsed = parse_archive(self.fixture(self.matrices), archive_format=MATRIX_FORMAT)
        self.assertEqual(parsed.provenance, "synthetic_demo")
        self.assertEqual(set(parsed.schema.channels), set(STARTING_PROFILE.channels))
        self.assertEqual([(cycle.source_cycle_key, cycle.source_pump_leakage) for cycle in parsed.cycles],
                         [("1", 0), ("2", 2)])
        self.assertEqual(parsed.cycles[1].uci_metadata.stability_flag, 1)
        self.assertEqual(parsed.cycles[1].uci_metadata.accumulator_pressure_bar, 115)

    def test_matrix_requires_native_sample_counts_aligned_rows_and_valid_profile_values(self):
        lines = self.matrices["TS1.txt"].splitlines(keepends=True)
        for filename, content, code in (
            ("TS1.txt", lines[0], "MATRIX_CYCLE_COUNT"),
            ("TS1.txt", self.matrices["TS1.txt"] + lines[0], "MATRIX_CYCLE_COUNT"),
            ("TS1.txt", "1.0\n" + lines[1], "SAMPLE_COUNT_MISMATCH"),
            ("TS1.txt", "NaN\t" + self.matrices["TS1.txt"].split("\t", 1)[1], "INVALID_SAMPLE_VALUE"),
            ("profile.txt", "20\t90\t3\t115\t1\n", "INVALID_PROFILE_ROW"),
        ):
            with self.subTest(code=code):
                self.assert_rejected({**self.matrices, filename: content}, code, archive_format=MATRIX_FORMAT)

    def test_compatible_schema_keeps_synthetic_and_user_input_outside_verified_domain(self):
        parsed = parse_archive(self.fixture(self.exchange))
        model = replace(STARTING_PROFILE, channels=(STARTING_PROFILE.channels[0],))
        for provenance, warning in ((parsed.provenance, "simulation"), ("user_declared", "physical domain")):
            with self.subTest(provenance=provenance):
                report = assess_compatibility(parsed.schema, model, extractor_version="features-1",
                                              required_extractor_version="features-1", provenance=provenance)
                self.assertTrue(report.schema_compatible)
                self.assertFalse(report.validated_domain)
                self.assertIn(warning, report.scope_warning)
                self.assertEqual(report.required_channels, model.channels)

    def test_model_requires_its_channels_and_exact_extractor(self):
        parsed = parse_archive(self.fixture(self.exchange))
        model = replace(STARTING_PROFILE, channels=(Channel("FS2", "l/min", 10, 600),))
        report = assess_compatibility(parsed.schema, model, extractor_version="features-1",
                                      required_extractor_version="features-2", provenance=parsed.provenance)
        self.assertFalse(report.schema_compatible)
        self.assertFalse(report.validated_domain)
        self.assertEqual({finding.code for finding in report.findings}, {"MISSING_CHANNEL", "EXTRACTOR_MISMATCH"})

    def test_model_channel_requirements_must_use_native_values(self):
        invalid_channels = (
            ((Channel("TS1", "K", 1, 60),), "UNIT_MISMATCH"),
            ((Channel("FS1", "l/min", 1, 60),), "RATE_MISMATCH"),
            ((STARTING_PROFILE.channels[0],) * 2, "DUPLICATE_CHANNEL"),
            ((), "EMPTY_MODEL_CHANNELS"),
        )
        for channels, code in invalid_channels:
            with self.subTest(code=code):
                model = replace(STARTING_PROFILE, channels=channels)
                report = assess_compatibility(STARTING_PROFILE, model, extractor_version="features-1",
                                              required_extractor_version="features-1", provenance="synthetic_demo")
                self.assertFalse(report.schema_compatible)
                self.assertIn(code, {finding.code for finding in report.findings})

    def test_generator_is_reproducible_within_the_same_runtime(self):
        path = self.fixture(self.exchange)
        first = hashlib.sha256(path.read_bytes()).digest()
        self.assertEqual(hashlib.sha256(self.fixture(exchange_members()).read_bytes()).digest(), first)


if __name__ == "__main__":
    unittest.main()
