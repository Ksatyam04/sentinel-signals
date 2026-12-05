# Native-cycle features and split audits

S05 is an offline Python pipeline for the pump-leakage task. It validates a local immutable ZIP, computes within-cycle predictors, and builds an assignment manifest from the source's 0/1/2 pump-leakage labels. This implementation returns in-memory records and serializable manifest bytes. The API feature jobs, persistent artifact publication, model training and exposure-ledger transactions are later milestones.

## Feature definitions

`hydraulic-features-v1` computes these features in a fixed order for each selected channel over its complete 60-second recording.

| Features | Definition | Unit |
| --- | --- | --- |
| Mean, standard deviation and RMS | Arithmetic mean, population standard deviation with divisor N, and root mean square around zero | Native channel unit |
| Minimum, maximum, range and quartiles | Range is maximum minus minimum. Quartiles use linear interpolation at ranks `(N−1)q` for q equal to 0.25, 0.5 and 0.75. | Native channel unit |
| Slope | Ordinary least-squares slope against native seconds `sample_index / rate` | Native channel unit per second |
| Peak frequency and amplitude | Strongest non-DC bin in the one-sided FFT of the mean-centered signal, using the full unpadded cycle. The amplitude uses `2·abs(FFT[k])/N` and uses a factor of 1 at Nyquist. Both fields are zero for a constant signal. | Hz and native channel unit |

The bin spacing is 1/60 Hz, with an upper bound of half the declared native rate. Off-bin frequencies can spread across bins. Temperature RMS is relative to the declared Celsius zero. The spectral fields describe the sampled waveform. A 1 Hz signal supports frequency content only through 0.5 Hz. The mean uses compensated summation, with a scaled calculation if the sum would overflow. Standard deviation, slope and spectral features remove the native offset before normalization to retain small representable changes. The extractor rejects features beyond the finite float64 range.

The default `low_memory_v1` uses PS1 and PS3 at 100 Hz in bar, EPS1 at 100 Hz in W, FS1 at 10 Hz in l/min, and TS1 at 1 Hz in °C. The `full_physical_v1` profile requires all 14 native physical channels and excludes CE, SE and CP. The parser rejects mismatched native units, rates, counts or channel declarations. Every predictor definition retains its sensor, native rate and resulting unit. The extractor reads matrix data one channel row at a time. Exchange CSV samples may arrive in arbitrary order, so the reader uses temporary indexed float64 storage under the supplied scratch directory, or the ZIP's directory by default. Memory holds one raw native channel at a time plus the compact feature rows and validation indexes.

## Assignment rules

- A stable cycle hash combines the exact native-order float64 samples from PS1, PS3, EPS1, FS1 and TS1. It normalizes signed zero and uses fixed byte order. The hash is independent of ZIP packing, cycle keys, source labels and feature selection. Identical anchor signals stay together even when other channels differ. Changed native samples or uncertain external lineage still require the evaluation contract's provenance and exposure review.
- `cycle_stratified` uses the seed to order canonical groups within each pump-leakage class. Each class needs at least one group for holdout and one per development fold. The holdout fraction is a target per class, rounded to the nearest group with half rounded up and constrained by fold support. Aliases can make the realized cycle fraction differ. Development groups are distributed across validation folds. Training for one fold draws from the other development folds.
- `cycle_index_sensitivity` uses native matrix row order, places the requested tail block in holdout and divides the earlier rows into contiguous development folds. It reports missing class support and rejects any boundary that cuts a canonical group. Row order supplies a sensitivity analysis without verified timestamps or run IDs.
- The manifest records the archive digest, extractor version, profile, ordered predictor names, split options, canonical assignments, per-class cycle counts and limitations. A null validation fold means final holdout. Canonical JSON bytes have a SHA-256 digest. Row-level labels stay in the source metadata returned by the same extraction call. Split construction and auditing require the predictor batch and source metadata to agree on ZIP digest, archive format and cycle keys. The audit rejects duplicate assignments, groups that cross partitions and predictor columns outside the versioned allowlist. `load_split` rebuilds a saved manifest and checks that its bytes match exactly.
- Assign cycles before windows. Any optional window supplied for audit must stay within the 60-second cycle and inherit that cycle's validation fold or holdout. Overlapping windows within the same partition remain correlated observations.

Use the manifest's holdout boundary with the verified source family and canonical group keys in the persistent exposure ledger when training and evaluation are wired. An assignment hash cannot certify fresh data, override an earlier exposure, or accept a human label.

## Local Python usage

```python
from pathlib import Path

from backend.app.archives import MATRIX_FORMAT
from backend.app.features import extract_archive_features
from backend.app.splits import audit_split, build_split, load_split

# Point to a staged local matrix ZIP with enough distinct labeled cycles in each class.
features, source = extract_archive_features(Path("data/uploads/local-matrix.zip"), archive_format=MATRIX_FORMAT)
manifest = build_split(features, source, seed=12, holdout_fraction=0.2, cv_folds=3)
payload = manifest.to_bytes()
restored = load_split(payload, features, source)
audit_split(restored, features, source)
```

The synthetic archive and signal regressions run with `python -m unittest backend.tests.test_features_splits -v`. The UCI hydraulic rigs remain the documented source for the native schema under CC BY 4.0. The S05 fixtures use original invented signals and labels. [Dataset attribution](../ML_EVALUATION.md#data-meaning)

## Verification

The December 4, 2026 checkpoint passed 12 S05 tests. The follow-up passed all 14 S05 tests on Windows AMD64 with eight logical CPUs, Python 3.12.10 and NumPy 2.2.6.

- Known signals covered a constant pressure, ramps at 100, 10 and 1 Hz, a 2 Hz sinusoid with amplitude 3 l/min, and a 0.5 Hz Nyquist peak with amplitude 2 °C. The large-offset fixture first returned a range of 2.2204460492503135 °C for an exact 2 °C spread. After the fix it returned a 2 °C range, a 1 °C standard deviation and a 1 °C Nyquist amplitude.
- The mean of the repeating sequence `1e16, 1, -1e16` was approximately `0.0740 °C` before compensated summation and matched the expected `1/3 °C` after the fix. The overflow fallback reproduced `5e307 °C` for equal counts of `0` and `1e308 °C`.
- The 15-cycle synthetic split used seed 12, a 0.2 target holdout fraction and three folds. It reproduced its manifest bytes after input reordering and assigned four development cycles and one holdout cycle per class. The audit rejected windows that crossed folds or the holdout boundary, aliases assigned to separate partitions, leaked target and identity columns, and metadata from a different ZIP with the same cycle keys. A reload reproduced the saved bytes and rejected reordered assignments, inserted predictors and removed limitations.
- The follow-up native project verification exited 0. It ran 39 backend tests, 15 frontend tests, the frontend build, a read-only smoke check, PostgreSQL 17.12 tenant authorization checks across 25 tables, and the Chromium upload and validation workflow.

The ignored `logs/verify-s05-20261204T184511.987655Z.json` receipt records the runtime, split options and source and assignment hashes for the synthetic fixture. Its assignment hash matches the original checkpoint.
