"""S05 regressions using only original synthetic hydraulic signals and labels."""

from dataclasses import replace
from hashlib import sha256
import json
from math import cos, pi, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from backend.app.archives import MATRIX_FORMAT, ArchiveRejected, ParsedCycle
from backend.app.compatibility import CHANNEL_BY_ID, STARTING_SENSOR_IDS
from backend.app.features import (
    EXTRACTOR_VERSION, FEATURE_PROFILES, LOW_MEMORY_PROFILE, STATISTICS,
    FeatureColumn, extract_archive_features as extract, feature_columns, signal_features,
)
from backend.app.splits import SENSITIVITY, WindowAssignment, audit_split, build_split, load_split
from data.fixtures.synthetic_archives import exchange_members, matrix_members, write_synthetic_zip


ROOT = Path(__file__).resolve().parents[2]


class KnownSignalsTest(unittest.TestCase):
    def features(self, sensor, sample):
        channel = CHANNEL_BY_ID[sensor]
        values = [sample(i, channel.sample_rate_hz) for i in range(channel.samples_per_cycle)]
        return dict(zip(STATISTICS, signal_features(channel, values), strict=True))

    def test_constant_statistics(self):
        values = self.features("PS1", lambda i, rate: -4)
        self.assertEqual(values, dict(zip(STATISTICS, (-4, 0, 4, -4, -4, 0, -4, -4, -4, 0, 0, 0))))

    def test_native_time_ramp_quantiles_and_units(self):
        native = {"PS1": ("bar", 100), "PS3": ("bar", 100), "EPS1": ("W", 100),
                  "FS1": ("l/min", 10), "TS1": ("\N{DEGREE SIGN}C", 1)}
        columns = {column.name: column for column in feature_columns(LOW_MEMORY_PROFILE)}
        for sensor, (unit, rate) in native.items():
            with self.subTest(sensor=sensor):
                last = 2 * (60 * rate - 1) / rate
                values = self.features(sensor, lambda i, rate: 2 * i / rate)
                self.assertAlmostEqual(values["slope"], 2.0)
                self.assertAlmostEqual(values["mean"], last / 2)
                self.assertAlmostEqual(values["std"], sqrt(((60 * rate)**2 - 1) / 3) / rate)
                self.assertAlmostEqual(values["range"], last)
                for key, fraction in (("q25", 0.25), ("q50", 0.5), ("q75", 0.75)):
                    self.assertAlmostEqual(values[key], last * fraction)
                for statistic in STATISTICS:
                    column = columns[f"{sensor}__{statistic}"]
                    expected_unit = {"slope": f"{unit}/s", "peak_frequency": "Hz"}.get(statistic, unit)
                    self.assertEqual((column.unit, column.sample_rate_hz), (expected_unit, rate))

    def test_fft_peak_with_offset_and_at_nyquist(self):
        values = self.features("FS1", lambda i, rate: 11 + 3 * cos(2 * pi * 2 * i / rate))
        self.assertAlmostEqual(values["mean"], 11)
        self.assertAlmostEqual(values["rms"], sqrt(121 + 9 / 2))
        self.assertAlmostEqual(values["peak_frequency"], 2)
        self.assertAlmostEqual(values["peak_amplitude"], 3)
        nyquist = self.features("TS1", lambda i, rate: 7 + 2 * (-1) ** i)
        self.assertAlmostEqual(nyquist["peak_frequency"], 0.5)
        self.assertAlmostEqual(nyquist["peak_amplitude"], 2)

    def test_small_native_variation_survives_large_offset(self):
        values = self.features("TS1", lambda i, rate: 1e16 + 2 * (i % 2))
        self.assertEqual(values["range"], 2)
        self.assertAlmostEqual(values["std"], 1)
        self.assertAlmostEqual(values["peak_frequency"], 0.5)
        self.assertAlmostEqual(values["peak_amplitude"], 1)

    def test_mean_retains_small_values_when_large_readings_cancel(self):
        values = self.features("TS1", lambda i, rate: (1e16, 1.0, -1e16)[i % 3])
        self.assertAlmostEqual(values["mean"], 1 / 3)
        large = self.features("TS1", lambda i, rate: 1e308 if i % 2 else 0.0)
        self.assertEqual(large["mean"], 5e307)

    def test_incompatible_and_non_finite_features_are_rejected(self):
        channel = CHANNEL_BY_ID["TS1"]
        with self.assertRaisesRegex(ValueError, "native channel"):
            signal_features(replace(channel, sample_rate_hz=10), [1] * 60)
        for samples in ([1] * 59, [1] * 59 + [float("nan")]):
            with self.assertRaisesRegex(ValueError, "complete finite"):
                signal_features(channel, samples)
        with self.assertRaisesRegex(ValueError, "float64 range"):
            self.features("TS1", lambda i, rate: 1e308 * (-1) ** i)


class ArchiveFeaturesTest(unittest.TestCase):
    def test_exchange_repack_reorder_and_label_change_preserve_predictors(self):
        with TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            members = exchange_members()
            original = write_synthetic_zip(root / "original.zip", members)
            header, *samples = members["samples.csv"].splitlines(keepends=True)
            members["samples.csv"] = header + "".join(
                row.replace("synthetic-1,", "alias,").rstrip() + "0\n" for row in reversed(samples)
            )
            members["labels.csv"] = "cycle_id,pump_leakage\nalias,2\n"
            alias = write_synthetic_zip(root / "alias.zip", dict(reversed(list(members.items()))))
            first, first_meta = extract(original)
            second, second_meta = extract(alias)
            matrix = {}
            with ZipFile(original) as zip_file:
                for row in zip_file.read("samples.csv").decode().splitlines()[1:]:
                    _, sensor, _, value = row.split(",")
                    matrix.setdefault(sensor, []).append(value)
            matrix_members_from_exchange = {f"{sensor}.txt": "\t".join(values) + "\n"
                                            for sensor, values in matrix.items()}
            matrix_members_from_exchange["profile.txt"] = "100\t100\t0\t130\t0\n"
            matrix_archive = write_synthetic_zip(root / "matrix.zip", matrix_members_from_exchange)
            matrix_features, _ = extract(matrix_archive, archive_format=MATRIX_FORMAT)
            self.assertEqual(extract(original), (first, first_meta))
            self.assertEqual(first.source_sha256, sha256(original.read_bytes()).hexdigest())
            self.assertNotEqual(first.source_sha256, second.source_sha256)
            self.assertNotEqual(first_meta.cycles[0].source_pump_leakage, second_meta.cycles[0].source_pump_leakage)
            self.assertEqual(first.rows[0].predictors, second.rows[0].predictors)
            self.assertEqual(first.rows[0].canonical_group_sha256, second.rows[0].canonical_group_sha256)
            self.assertEqual(first.rows[0].canonical_group_sha256, matrix_features.rows[0].canonical_group_sha256)
            self.assertEqual(first.rows[0].predictors, matrix_features.rows[0].predictors)
            self.assertEqual(len(first.rows[0].predictors), 60)
            with self.assertRaisesRegex(ValueError, "missing channels"):
                extract(original, profile="full_physical_v1")
            members["samples.csv"] += samples[0]
            with self.assertRaises(ArchiveRejected):
                extract(write_synthetic_zip(root / "incompatible.zip", members))
            self.assertEqual(set(path.suffix for path in root.iterdir()), {".zip"})

    def test_full_physical_uses_same_canonical_group_and_excludes_virtual_channels(self):
        with TemporaryDirectory(dir=ROOT) as directory:
            members = matrix_members()
            for sensor in CHANNEL_BY_ID.keys() - set(STARTING_SENSOR_IDS):
                count = CHANNEL_BY_ID[sensor].samples_per_cycle
                members[f"{sensor}.txt"] = "".join(
                    "\t".join(str((i + row) % 217) for i in range(count)) + "\n" for row in range(2)
                )
            archive = write_synthetic_zip(Path(directory) / "physical.zip", members)
            low, _ = extract(archive, archive_format=MATRIX_FORMAT)
            full, _ = extract(archive, archive_format=MATRIX_FORMAT, profile="full_physical_v1")
            self.assertEqual([row.canonical_group_sha256 for row in low.rows],
                             [row.canonical_group_sha256 for row in full.rows])
            self.assertEqual(len(full.columns), 14 * len(STATISTICS))
            self.assertTrue({"CE", "SE", "CP"}.isdisjoint(column.sensor_id for column in full.columns))
            self.assertEqual({column.sensor_id for column in full.columns}, set(FEATURE_PROFILES["full_physical_v1"]))


class SplitAuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory(dir=ROOT) as directory:
            members = {"profile.txt": "".join(f"100\t100\t{label}\t130\t0\n" for label in (0, 1, 2) for _ in range(5))}
            for sensor in STARTING_SENSOR_IDS:
                channel = CHANNEL_BY_ID[sensor]
                members[f"{sensor}.txt"] = "".join(
                    "\t".join(str(row * 1000 + (i * i + 11 * i) % 997) for i in range(channel.samples_per_cycle))
                    + "\n" for row in range(15)
                )
            archive = write_synthetic_zip(Path(directory) / "synthetic-split.zip", members)
            cls.batch, cls.source = extract(archive, archive_format=MATRIX_FORMAT)
            members["profile.txt"] = members["profile.txt"].replace("100\t100", "20\t100", 1)
            other = write_synthetic_zip(Path(directory) / "synthetic-other.zip", members)
            cls.other_batch, cls.other_source = extract(other, archive_format=MATRIX_FORMAT)

    def split(self, batch=None, source=None, **options):
        return build_split(batch or self.batch, source or self.source,
                           **({"seed": 12, "holdout_fraction": 0.2, "cv_folds": 3} | options))

    def test_stratification_is_reproducible_with_recorded_support_and_lineage(self):
        manifest = self.split()
        reordered_batch = replace(self.batch, rows=self.batch.rows[::-1])
        reordered_source = replace(self.source, cycles=self.source.cycles[::-1])
        self.assertEqual(manifest.to_bytes(), self.split(reordered_batch, reordered_source).to_bytes())
        self.assertNotEqual(manifest.assignments, self.split(seed=13).assignments)
        self.assertEqual(manifest.support.development, (4, 4, 4))
        self.assertEqual(manifest.support.holdout, (1, 1, 1))
        self.assertEqual(manifest.support.validation_folds, ((2, 2, 2), (1, 1, 1), (1, 1, 1)))
        payload = json.loads(manifest.to_bytes())
        self.assertEqual(manifest.assignment_sha256, sha256(manifest.to_bytes()).hexdigest())
        self.assertEqual(payload["extractor_version"], EXTRACTOR_VERSION)
        self.assertEqual(payload["source_sha256"], self.batch.source_sha256)
        self.assertTrue(all("pump_leakage" not in assignment for assignment in payload["assignments"]))
        audit_split(manifest, self.batch, self.source)
        with self.assertRaisesRegex(ValueError, "do not reproduce"):
            audit_split(replace(manifest, seed=13), self.batch, self.source)

    def test_split_rejects_metadata_from_another_archive_with_the_same_cycles(self):
        self.assertEqual(self.batch.rows, self.other_batch.rows)
        self.assertNotEqual(self.batch.source_sha256, self.other_batch.source_sha256)
        with self.assertRaisesRegex(ValueError, "same archive"):
            self.split(source=self.other_source)
        with self.assertRaisesRegex(ValueError, "same archive"):
            audit_split(self.split(), self.batch, self.other_source)

    def test_saved_manifest_requires_canonical_assignments_and_scientific_limitations(self):
        manifest = self.split(method=SENSITIVITY)
        self.assertEqual(load_split(manifest.to_bytes(), self.batch, self.source), manifest)
        for edited in (replace(manifest, limitations=()), replace(manifest, assignments=manifest.assignments[::-1]),
                       replace(manifest, predictor_columns=manifest.predictor_columns + ("pump_leakage",))):
            with self.subTest(edited=edited.assignment_sha256):
                with self.assertRaises(ValueError):
                    audit_split(edited, self.batch, self.source)
                with self.assertRaises(ValueError):
                    load_split(edited.to_bytes(), self.batch, self.source)
        for invalid in (b"[", b"[]", b"{}", manifest.to_bytes() + b"\n"):
            with self.assertRaises(ValueError):
                load_split(invalid, self.batch, self.source)

    def test_windows_inherit_cycle_fold_including_holdout_and_duplicate_aliases(self):
        first = self.batch.rows[0]
        alias_batch = replace(self.batch, rows=self.batch.rows + (replace(first, cycle_key="alias"),))
        alias_source = replace(self.source, cycles=self.source.cycles + (ParsedCycle("alias", 0),))
        manifest = self.split(alias_batch, alias_source)
        folds = {item.cycle_key: item.validation_fold for item in manifest.assignments}
        self.assertEqual(folds[first.cycle_key], folds["alias"])
        holdout = next(key for key, fold in folds.items() if fold is None)
        development = next(key for key, fold in folds.items() if fold is not None)
        windows = (
            WindowAssignment(holdout, 0, 20, None), WindowAssignment(holdout, 10, 30, None),
            WindowAssignment(development, 0, 40, folds[development]),
            WindowAssignment("alias", 5, 25, folds["alias"]),
        )
        audit_split(manifest, alias_batch, alias_source, windows=windows)
        for wrong in (replace(windows[0], validation_fold=0), replace(windows[2], validation_fold=None),
                      replace(windows[0], cycle_key="unknown"), replace(windows[0], end_seconds=61),
                      replace(windows[2], validation_fold=(folds[development] + 1) % manifest.cv_folds)):
            with self.assertRaisesRegex(ValueError, "window must stay"):
                audit_split(manifest, alias_batch, alias_source, windows=(*windows, wrong))
        wrong_fold = 0 if folds["alias"] is None else None
        assignments = tuple(replace(item, validation_fold=wrong_fold) if item.cycle_key == "alias" else item
                            for item in manifest.assignments)
        with self.assertRaisesRegex(ValueError, "canonical cycle group crosses"):
            audit_split(replace(manifest, assignments=assignments), alias_batch, alias_source)
        with self.assertRaisesRegex(ValueError, "exactly once"):
            audit_split(replace(manifest, assignments=manifest.assignments + (manifest.assignments[0],)),
                        alias_batch, alias_source)

    def test_predictor_allowlist_rejects_profile_labels_and_identity_columns(self):
        manifest = self.split()
        for name in ("pump_leakage", "reference_target", "cooler_condition_percent", "valve_condition_percent",
                     "accumulator_pressure_bar", "stability_flag", "cycle_id", "validation_fold", "asset_id"):
            with self.subTest(column=name):
                column = FeatureColumn(name, "PS1", "bar", 100)
                tampered_batch = replace(self.batch, columns=self.batch.columns + (column,))
                with self.assertRaisesRegex(ValueError, "predictors|Predictors"):
                    self.split(tampered_batch)
                tampered_manifest = replace(manifest, predictor_columns=manifest.predictor_columns + (name,))
                with self.assertRaisesRegex(ValueError, "allowlist"):
                    audit_split(tampered_manifest, self.batch, self.source)

    def test_support_and_original_row_order_constraints(self):
        with self.assertRaisesRegex(ValueError, "distinct cycle groups"):
            self.split(cv_folds=5)
        no_label = replace(self.source.cycles[0], source_pump_leakage=None)
        with self.assertRaisesRegex(ValueError, "needs a pump-leakage label"):
            self.split(source=replace(self.source, cycles=(no_label, *self.source.cycles[1:])))
        manifest = self.split(method=SENSITIVITY)
        self.assertEqual({item.cycle_key for item in manifest.assignments if item.validation_fold is None},
                         {"13", "14", "15"})
        self.assertEqual(manifest.support.holdout, (0, 0, 3))
        self.assertTrue(any("lack class support" in note for note in manifest.limitations))
        audit_split(manifest, self.batch, self.source)
        with self.assertRaisesRegex(ValueError, "original matrix row order"):
            self.split(source=replace(self.source, cycles=self.source.cycles[::-1]), method=SENSITIVITY)


if __name__ == "__main__":
    unittest.main()
