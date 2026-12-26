# Hydraulic archive validation

## Native profile

`hydraulic-cycle-v1`, schema version `1`, describes 60-second completed cycles. The starting profile requires the following channels. Additional channels from the same documented UCI sensor catalog may be supplied with their exact native units and rates. [UCI source and sensor definitions](https://archive.ics.uci.edu/dataset/447/condition+monitoring+of+hydraulic+systems)

| Channel | Unit | Sample rate | Samples per cycle |
| --- | --- | ---: | ---: |
| PS1, PS3 | bar | 100 Hz | 6,000 each |
| EPS1 | W | 100 Hz | 6,000 |
| FS1 | l/min | 10 Hz | 600 |
| TS1 | °C | 1 Hz | 60 |

The parser checks native units, rates, duration and sample coverage. Resampling, unit conversion and imputation require a separate versioned transform. The model compatibility report requires each model channel and the exact extractor version. A schema-compatible synthetic archive receives a simulation warning. A schema-compatible user declaration receives an external-domain warning. [Scientific and model-governance contract](../ML_EVALUATION.md)

## Archive formats

Both formats use a single-volume ZIP with regular, root-level members. Use stored or DEFLATE compression and UTF-8 text without a byte-order mark. The parser takes a server-staged path and reads members without extracting files.

| Format | Contents |
| --- | --- |
| `sentinel_long_csv_zip` | `manifest.json`, `samples.csv` and optional `labels.csv` |
| `uci447_zip` | `profile.txt` and one headerless `.txt` matrix for each sensor, including the five required channels |

The exchange manifest uses the `ExchangeManifest` fields `schema_key`, `schema_version`, `duration_seconds`, `channels`, `provenance` and `domain_notes`. Each channel declares `sensor_id`, `unit`, `sample_rate_hz` and `samples_per_cycle`. The parser accepts `user_declared` and `synthetic_demo` declarations. It rejects `reference_uci447` in an exchange manifest. The manifest defines the format rather than relying on sample counts to infer rates. [API field definitions](../API.yaml)

The sample header is `cycle_id,sensor_id,sample_index,value`. Use 0-based integer sample indexes and finite decimal values. Each index must appear exactly once per cycle and channel. Records may arrive in any order. Cycle IDs are 1–100 ASCII characters and start with a letter, digit or underscore. Subsequent characters may also include periods and hyphens. The optional label header is `cycle_id,pump_leakage`. A label must refer to a present cycle, occur once per cycle, and be an integer in `{0, 1, 2}`.

Matrix files use tab-separated values and one row per cycle. The documented sensor catalog supplies the rates and units. The parser validates width, finite values and row alignment against `profile.txt` and uses the 1-based row number as the source cycle key. The third profile column supplies pump leakage. Cooler and valve condition, accumulator pressure and stability appear separately as metadata. A `synthetic_demo` ZIP comment identifies a synthetic matrix fixture. Other matrix inputs are classified as user-declared. The trusted UCI importer has a separate source and member hash gate. This checkpoint exercised the flat format with synthetic matrices only.

## Bounds and failure handling

Server callers can set `ArchiveLimits`. Defaults are 100 MiB compressed, 2 GiB expanded, 200:1 expansion per member, 100 million sample or label records, and 2,500 cycles. These are parser defaults. A trusted importer must measure its verified package before choosing its own limits. The parser also bounds the central directory, member names, manifest size and text record lengths. It rejects traversal, duplicate paths, nonregular files, nested archives and unexpected members before opening payloads.

A complete scan returns the native schema, provenance declaration and cycle metadata. The parser rejects an archive on a malformed record, missing native samples or an archive error, and returns no partial result. A structured finding identifies the cycle and sensor when available. Fail-fast validation and bounded memory keep an incomplete cycle from reaching later steps while allowing interleaved exchange records. Later application jobs can persist the findings within the authorized workspace. Keep source records and private identifiers out of shared logs.

## Synthetic fixture dataset card

The local generator invents all signal values and labels. Its default exchange fixture has one 60-second cycle and 18,660 sample records. The matrix fixture has two cycles and 37,320 sample values. Generated ZIPs carry a `synthetic_demo` comment and exchange fixtures also declare synthetic provenance in their manifest. Unit tests create the archives in an ignored project directory and clean them up. Tests vary these fixtures to exercise invalid paths, limits, declarations, sample coverage and labels. [Fixture generator](../data/fixtures/synthetic_archives.py)

The browser acceptance suite also submits a generated archive named `uci447-reference.zip` whose manifest claims official provenance. On December 26, the worker quarantined it with `INVALID_PROVENANCE`, and Chromium displayed the persisted finding. The asset API returned HTTP 422 for a client-supplied `reference_uci447` declaration. [Native browser checks](native-recovery.md)

These fixtures demonstrate parser and compatibility behavior. Source labels remain separate from human-accepted operational labels and are excluded from predictors. The fixture run supplies no model performance evidence or holdout evaluation. UCI credits the source dataset to Nikolai Helwig, Eliseo Pignanelli and Andreas Schütze under CC BY 4.0. The fixture generator uses the published schema and contains original, invented data. [UCI dataset citation and license](https://doi.org/10.24432/C5CW21)

The S05 split fixture generates 15 matrix cycles with five distinct signal groups per pump-leakage class. Its 60-second channel samples exercise native feature extraction and split isolation. The cycle order is generated for the test and carries no recording-time information. [Feature and split verification](features-and-splits.md#verification)

## Local verification

On 2026-12-01, `python -m unittest discover -s backend/tests -v` exited 0 with 25 tests, including 15 archive and compatibility tests. The valid exchange case cleared environment variables and disabled sockets and subprocess creation during the parse. Invalid fixtures returned findings for wrong rate, unit, duration, sample count and channels, as well as traversal and compressed, expanded, ratio, row and cycle limits. The matrix tests verified row alignment and separate label metadata.

On Windows AMD64 with 8 logical CPUs, Python 3.12.10 and zlib 1.3.1, the default fixtures produced these ZIP digests.

| Fixture | ZIP bytes | SHA-256 |
| --- | ---: | --- |
| Synthetic exchange | 60,839 | `919dab9b554647e151e0acdaccbc519964e7406b829afcfbd3d25e2e797faa12` |
| Synthetic matrices | 3,740 | `828a7d0fb8a58834ec8799bc3df93563b98b066d587e3733b9f0d6f79930e23b` |

The generator source SHA-256 at verification was `a8989ba215ac6ac7d984667e3545c4d52dcbbbc6e5edab49fe28d63e1f15acfc`.
