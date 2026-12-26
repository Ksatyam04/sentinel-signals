# Sentinel Signals

Local industrial sensor analysis with reproducible model evaluation and serving.

## Live demo

[Open the interactive demo](https://ksatyam04.github.io/sentinel-signals/) · [Read the demo source](docs/demo-app.mjs)

Validate a synthetic pump trace, pause and resume the replay, and inspect which cycles crossed the demo thresholds. The chart and observations explain each flag. The browser demo uses a deterministic threshold rule. The native setup below covers model evaluation, registry, inference, and operator review.

## Native Windows setup

The AI-assisted reference implementation includes sign-in, asset registration, local archive validation, development experiments, and a browser workbench for frozen models, release evaluation, inference, human review and monitoring. [Validation workbench](docs/validation-workbench.md) · [Development experiments](docs/development-experiments.md) · [Model registry](docs/model-registry.md) · [Inference and replay](docs/local-inference.md)

Use Python 3.12, Node.js 24 LTS with npm, Git, and the configured PostgreSQL 17 `psql` executable on `PATH`. The browser checks use installed Google Chrome or the Chromium executable specified in `SENTINEL_TEST_BROWSER`. The database checks use the existing native service at `127.0.0.1:5433/sentinel_dev`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
```

Use the existing `.env.local`. For a fresh checkout, copy `.env.example` to `.env.local` and supply the existing, separate runtime and migration logins as `DATABASE_URL` and `MIGRATION_DATABASE_URL`. Use one unquoted `KEY=value` per line, with URL-encoded credentials and no URL options. Keep both logins private. Git ignores `.env.local`, `dist/`, and `logs/`.

```powershell
.\.venv\Scripts\python.exe -m scripts.project doctor
.\.venv\Scripts\python.exe -m scripts.project migrate
.\.venv\Scripts\python.exe -m scripts.project seed
npm.cmd run build
```

The migration login needs to own the application objects and have permission to create the disposable verification schema in `sentinel_dev`. The runtime login needs schema usage and must be separate from the object owner, with no schema creation rights, superuser privileges, or RLS bypass.

The seed command creates a local demonstration workspace, an approved profile, and the owner login `owner@sentinel.example.com`. Set the password in the interactive prompt or supply a private `SENTINEL_DEMO_PASSWORD` environment variable. Running seed again preserves the account associated with that address.

From separate terminals in the repository root, run `.\.venv\Scripts\python.exe -m scripts.project serve` and `.\.venv\Scripts\python.exe -m scripts.project worker`. Open the [built workbench](http://127.0.0.1:8103/). For frontend development, run `npm.cmd --prefix frontend run dev` and open the [Vite workbench](http://127.0.0.1:5103/). The frontend proxies its API requests to port 8103.

```powershell
.\.venv\Scripts\python.exe -m scripts.project test
.\.venv\Scripts\python.exe -m scripts.project smoke
.\.venv\Scripts\python.exe -m scripts.project verify
```

| Command | Behavior |
| --- | --- |
| `doctor` | Checks tool versions, Git ignore status, and read-only connections with both configured PostgreSQL logins. |
| `test` | Runs the Python command, archive-validation, feature and split tests, a subprocess check for hard worker termination, the Node health-client tests and the database-independent Chromium component tests. |
| `smoke` | Sends a read-only query to the configured database using the ordinary runtime login. |
| `migrate` | Applies shared core, domain DDL, and migrations through 0007 in order. On the provisioned development baseline, verifies both baseline hashes before adopting the schema. Reruns verify the migration ledger. |
| `db-test` | Applies and reruns migrations in a disposable schema in `sentinel_dev`, checks two synthetic tenants and three roles through the runtime login, then checks the installed privileges in `public` read-only. |
| `validation-test` | Uses the built frontend, Chromium, native PostgreSQL, a disposable schema and a real worker. Requires port 8103 to be free. |
| `experiment-test` | Uploads synthetic native cycles over local HTTP and verifies feature extraction, split lineage, real fits, artifact hashes, tenant access and a sealed holdout in a disposable schema. |
| `registry-test` | Uses a disposable schema, local HTTP and the real worker to check frozen releases, one-time exposure, concurrent promotion and rollback. Add `--browser` after building to exercise the registry in Chromium. |
| `inference-test` | Uses a disposable schema and generated cycles to check compatibility, serving parity, durable replay, cancellation and authorization. Add `--browser` after building to exercise the live Inference screen in Chromium. |
| `review-test` | Uses a disposable schema and generated predictions to check acknowledgement, label provenance, corrections, concurrent review and authorization. Add `--browser` after building to exercise the Review workbench in Chromium. |
| `monitoring-test` | Uses a disposable PostgreSQL schema and generated archives to verify batch/reference statistics, accepted-label accuracy, simulation isolation and authorization. Add `--browser` after building to exercise the Monitoring workbench in Chromium. |
| `recovery-test` | Runs the generated Chromium walkthrough, cancels an active replay and a running development fit, and terminates a second replay worker after its first prediction. It restores the PostgreSQL dump and artifacts, then verifies cancelled history, expired-lease recovery and queued batch processing. Requires a built frontend, free loopback ports 8103 and 5103, and PostgreSQL 17 `pg_dump` and `pg_restore` beside the configured `psql`. |
| `verify` | Runs the native checks, frontend build, database authorization, development experiments, registry, inference, review, monitoring, browser validation and recovery suites. Records exit codes and source hashes in ignored `logs/verify-*.json` files. |

The worker runs validation and model processing in subprocesses. On Windows, each subprocess joins a Job Object that ends its work if the worker exits. PostgreSQL lease expiry controls when another worker can claim the interrupted job.

The recovery drill restarts the application with a restored disposable schema in `sentinel_dev` and an independent artifact directory. One transaction restores the schema, data and forced row-level security, revokes copied sessions and clears pending sign-in challenges. After fresh sign-in, the drill checks job and review history, authorized request replay and downloads. The replacement worker resumes an interrupted replay after its recorded lease expires and preserves the first prediction. It also scores a batch submitted before backup with the saved rollback activation. Retrying that submission returns its original receipt. A saved SSE cursor resumes while it is within the latest 1,000 tenant events. Once it ages out, the API requests resynchronization even though the event remains in PostgreSQL. The drill checks that a failed restore rolls back and a newly seeded split retains the original cycles' exposure history. Split assignment manifests stay private to local processing. Owners inspect eligible outcomes through the audited holdout endpoint. [Recovery evidence and scope](docs/native-recovery.md)

`recovery-test --separate-database` requires an empty `sentinel_s11_restore` already provisioned on the existing service and accessible to both configured roles. The browser uses generated hydraulic data with exploratory releases. Full MVP acceptance still requires trusted reference acquisition and hash verification, mixed-source training evidence and owner visual review. [Dataset and model cards](docs/development-experiments.md#model-and-dataset-cards)

## Validate a local archive

Sign in, register an asset under **Assets**, then upload a ZIP from **Datasets**. Owners and editors can submit archives. Viewers can inspect results. For an original synthetic example, generate an upload from the project root.

```powershell
New-Item -ItemType Directory -Force data/uploads
python -c "from pathlib import Path; from data.fixtures.synthetic_archives import exchange_members, write_synthetic_zip; write_synthetic_zip(Path('data/uploads/synthetic-example.zip'), exchange_members())"
```

Declare the asset **Synthetic** and choose **Exchange ZIP** for the generated fixture. The dataset page shows the original SHA-256 and the worker's validation stage and findings. Expand **Validated native channels** on a compatible dataset to see each channel's unit, rate and samples per cycle. Refresh or reopen the dataset link to recover the committed result. The browser polls the API if its event stream disconnects. A rejected archive stays in local quarantine with its findings. The **Jobs** page offers cancellation for queued or running validation. [Validation architecture and verification](docs/validation-workbench.md)

Open **Cycle records** on a valid dataset and choose **Inspect cycle** to plot a channel against seconds within that cycle. The plot retains the recorded rate and unit. Dense plots display observed minimum and maximum samples per time bucket. **Sample values** lists the displayed points, and low-rate channels show the full native sequence. [Cycle reads and resource limits](docs/native-recovery.md#validated-cycle-reads)

The dataset page offers the original ZIP for validated unlabeled exchange archives. Feature files, split manifests and fitted model bundles stay in local artifact storage. The browser reads metadata and computed results through the tenant API. To inspect source outcomes for a labeled training archive, an owner uses the registry's holdout inspection action, which records exposure and checks outstanding reservations.

## Offline archive validation

Run `python -m unittest backend.tests.test_archives -v` from the repository root with Python 3.12. The tests generate labeled synthetic exchange and matrix ZIPs and verify the parser and compatibility rules without a PostgreSQL connection or local configuration.

The parser reads a staged local ZIP and returns the validated native channel schema and cycle metadata, or structured rejection findings. Both formats use 60-second cycles with the five required starting channels. Model compatibility also checks the exact feature extractor version and reports the physical-domain warning separately. Verified UCI import is a later milestone. [Archive format, fixtures and verification](docs/archive-validation.md)

## Extract native-cycle features and audit a split

The offline Python pipeline reads an exchange or matrix ZIP through the native channel validator used by the worker. It produces versioned predictors with native units and rates and returns the source labels separately, bound to the same ZIP digest. The manifest keeps aliases of the same native cycle together and requires every window to inherit its parent cycle's development fold or final holdout. Reloading the saved manifest reproduces its assignments, predictor schema, class support and limitations from the original inputs. Reproduce the synthetic checks with `python -m unittest backend.tests.test_features_splits -v`. [Feature definitions, split protocol and Python usage](docs/features-and-splits.md)

## Run a bounded development experiment

Open **Experiments** and choose the validated training dataset. Extract native features and follow the saved job to completion. Seal a cycle split, then run the bounded comparison. The saved results show out-of-fold scores and class support for a dummy classifier, scaled logistic regression and a small random forest. Follow a candidate to **Models** to freeze it. The tenant API also exposes fold metrics, mistakes, budgets and artifact checksums. [API walkthrough and fixture cards](docs/development-experiments.md)

## Review and activate a frozen model

Open **Models** after a development experiment completes. An editor or owner can select and freeze a fitted version. An owner selects the evaluation split, declares external outcome exposure and may include up to three frozen baselines in the same bundle. Synthetic and user-declared sources use exploratory scope. Review the measured results, select an asset and supply a promotion reason. **Asset deployment history** shows the active release and lets an owner restore a retired release with its original evaluation. [Controls, scoring and verification](docs/model-registry.md)

## Run inference or paced local replay

On **Inference**, select an asset with an active release and choose one of its datasets. Check the native sensor schema and physical scope, acknowledge any warning, and start batch inference or paced local replay. Unknown channels block submission. Open a saved prediction to see its pump leakage class, model probabilities, versioned explanation and app publication time. **Download saved predictions (CSV)** exports the committed rows with dataset and model lineage, scope warnings and accepted labels where available. Replay simulates the processing of completed cycles in source-key order. **Pause display** holds the current view while the worker continues. Use **Open job** to request server-side cancellation. [Serving behavior and limits](docs/local-inference.md)

## Review a prediction and a human label

Open **Review** or select **Open prediction review** from an inference result. Owners and editors can mark a prediction as seen, request an inspection label, and submit the observed pump leakage class with its evidence source and notes. **Record review decision** requires a reason. Only an explicit acceptance sets the current label for the cycle. Rejection reopens the request, and a later accepted correction keeps the previous source, submitter and review details in the history. Viewers can read saved predictions and review history. [Review workflow and evidence](docs/annotation-review.md)

## Compare a processed batch with its development reference

In **Monitoring**, select an asset, a completed batch and a frozen reference model, then run the comparison. The saved report shows validation counts, inference timing, unit-labeled histograms against the model's development partition, and accuracy with accepted-label coverage. The KS distance requires at least 50 finite cycles per cohort. An incompatible reference shows the schema findings and leaves the feature comparison unavailable. Use **Simulation reports** for synthetic batches and paced replay. With a compatible reference, that view can apply a +1 bar offset to the PS1 mean feature and compare its distribution. [Monitoring methods and verification](docs/monitoring.md)

## Project documentation

- [Architecture](docs/architecture.md)
- [Native recovery drill and MVP verification limits](docs/native-recovery.md)
- [Dataset and model cards for the generated fixtures](docs/development-experiments.md#model-and-dataset-cards)
- [Local workbench threat model](docs/threat-model.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [S04 validation and test results](docs/validation-workbench.md#verification)
