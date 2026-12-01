# Sentinel Signals: dynamic asset condition workbench

## Product promise and limits

Build an interactive local product for registering assets, importing compatible hydraulic sensor cycles, running background feature/training/inference jobs, reviewing predictions, managing model versions and inspecting measured batch quality. The application must persist work across browser refreshes and process restarts. Its first validated task is pump-leakage classification on UCI hydraulic-rig cycles, with labels 0 (none), 1 (weak) and 2 (severe). A completed-cycle prediction is condition assessment, not advance failure warning or remaining useful life.

The official source contains one experimental rig, not a fleet. Registering several demonstration assets does not create evidence of cross-machine generalization. A user upload can be structurally compatible while remaining outside the model's validated physical domain. Show both facts independently. Never predict arbitrary unknown sensor data merely because a CSV has numeric columns.

## Complete user journeys

1. An owner signs in and creates an asset with an identifier, location label, user-declared or synthetic provenance and approved schema profile. Only the trusted reference importer may create/mark the dedicated public-reference asset after verifying its source manifest and hashes. A user-provided name, URL, archive manifest or provenance field cannot grant verified-reference status. Synthetic assets are marked simulations.
2. An analyst chooses **Import official reference** or uploads a supported archive. The server creates a dataset record, stores an immutable original and schedules validation. The interface shows real persisted job progress. Validation findings identify missing channels, incorrect rates, invalid units, malformed samples and quarantined cycles. Only a validated dataset can proceed.
3. The analyst opens a cycle, inspects signal plots at native sampling rates and schedules feature extraction. A feature-set record captures source hash, extractor version, selected channels and units. Feature extraction is deterministic and does not learn from the full dataset.
4. The analyst starts an experiment using an approved split protocol and bounded candidate list. The worker runs dummy, logistic-regression and small-tree baselines on development data. Results include real class support, mistakes, configuration and resource use. No fabricated score is prefilled.
5. The analyst freezes a chosen candidate. An owner requests its permitted release evaluation, then promotes it to an asset scope with a reason. A transaction updates the active deployment and appends a registry event. Rollback selects a previously promoted immutable version without retraining.
6. An operator chooses an asset and compatible dataset, previews a compatibility report and starts batch inference or **paced local replay**. Replay is a display/processing simulation of completed cycles, not live hardware streaming or verified chronological history. Predictions arrive as durable records; refresh/reconnect resumes from persisted state.
7. The operator inspects signal/feature evidence, acknowledges an alert and optionally requests a label. Acknowledgement means “seen,” not “correct prediction.” A label request can receive a human annotation with source and notes; it becomes accepted ground truth only through the defined review action.
8. The monitoring view compares actual processed batches with the selected training reference, and shows performance only where accepted labels exist. Synthetic perturbations appear in a separate simulation view and never inflate measured operational results.

## Architecture and decisions

React with TypeScript provides routed screens, forms, tables and accessible charts. FastAPI/Pydantic owns authentication, authorization, validation, contracts and job requests. PostgreSQL persists all business state. A separate Python worker polls leased jobs using short `FOR UPDATE SKIP LOCKED` transactions. Commit a lease before expensive work; never hold database locks during model fitting. Guard completion with the lease token. Retry only idempotent stages and recover expired leases.

NumPy/SciPy implement documented signal features; scikit-learn pipelines keep learned transforms within training folds. Store raw archives, Parquet features and model bundles in a configured local artifact directory, with relative paths and hashes in PostgreSQL. The API streams authorized artifacts; it never exposes arbitrary filesystem paths. Start with one worker and explicit CPU/thread limits. Docker Compose is optional; native Windows Python, Node and PostgreSQL startup must also work. No paid API, hosted database, GPU or cloud inference is required.

The React client receives job changes through the shared tenant SSE endpoint with Last-Event-ID and reconnect/resynchronization, plus authenticated polling fallback. Neither route may synthesize progress. Notifications are in-app only; no email or messaging integration is needed. Use shared HttpOnly session cookies, CSRF validation and tenant membership checks. Run API port 8103, frontend port 5103 and isolated PostgreSQL 17 database sentinel_dev. Shared core.sql is applied before this project's domain schema.

## Functional requirements

- Every asset, dataset, model, job, prediction, annotation and artifact belongs to a workspace; every access checks membership and role.
- Roles are owner/editor/viewer. Owner manages releases, configuration and retention; editor performs the analyst/operator workflows, including import, training, inference and review; viewer reads authorized results. These are capability boundaries, not four separate analyst/operator accounts.
- Dataset states: `uploaded`, `validating`, `valid`, `invalid`, `quarantined`, `deleted`. A failed import retains its error report and original hash until deletion.
- Shared job states are `queued`, `running`, `succeeded`, `failed`, `cancelled`, `dead_letter`. A cancellation request is a control flag while a job remains running; workers transition to cancelled at a safe checkpoint. Stage, hash, close and finalize immutable files first; then atomically commit their metadata/pointers with the result record under the current lease. A failed metadata transaction leaves an unreferenced artifact for reconciliation. PostgreSQL and filesystem changes are not one atomic transaction.
- Registry versions are immutable after freezing. Deployment history, evaluation policy and promotion reasons remain visible. An exploratory demonstration release carries a persistent warning; it does not obtain a new unbiased score from a consumed holdout.
- Review states distinguish unread, acknowledged, label requested, label submitted and label accepted. Corrections append history rather than silently replacing provenance.
- All meaningful tables support filtering, stable pagination and links to detailed records. Exported CSV protects against spreadsheet-formula injection.

## Data and compatibility contract

Use `hydraulic-cycle-v1`: 60-second cycles with explicit channel names, sample rates, units and sample counts. The reference archive supplies tab-separated sensor matrices and `profile.txt`; preserve cycle IDs from row identities. An exchange archive contains `manifest.json`, `samples.csv` and optionally `labels.csv`. Samples use `cycle_id,sensor_id,sample_index,value`; the manifest declares rates, units, duration and provenance. Never infer rate from row count alone.

The low-memory starting profile selects PS1/PS3 at 100 Hz in bar, EPS1 at 100 Hz in W, FS1 at 10 Hz in l/min and TS1 at 1 Hz in degrees Celsius. Validate those names against the official source before implementation. A model records its exact required channels; no silent resampling, unit conversion or missing-channel imputation is allowed. A separately versioned, tested transform can later support an explicit conversion. Other condition labels, stability flags and IDs cannot become predictors by accident.

Derive `validation_scope` from the actual verified training data rather than a client value or database default: `single_reference_rig`, `user_declared_unvalidated`, `synthetic_only` or `mixed_unvalidated`. The first describes the reference source boundary, not proof of useful accuracy or generalization. Record source checks and model-evaluation status separately. Canonical cycle exposure survives copies and new split seeds; the registry protocol in `ML_EVALUATION.md` controls fresh versus exploratory evaluation across those versions.

## Reliability, privacy and deployment

Validate archive member paths, file types, expanded size and compression ratio before extraction. Reject executable content, nested archives and path traversal. Use configurable disk/row/cycle quotas; inspect the official archive's expanded size before setting its import limit. Stream large files and process one sensor at a time. Do not store uploaded data in Git or send it to external models. Explain retention and deletion in the UI; block deletion while an active job depends on the data, then offer cancellation or later deletion.

Provide migration, seed, health-check, backup/restore and local-reset commands. A reset requires an explicit local development flag and must never target a nondevelopment database accidentally. Release acceptance requires a working browser demonstration with real database/worker interaction, not screenshots of mocked responses. See `ACCEPTANCE.md` for evidence and `ML_EVALUATION.md` for scientific boundaries.

Source: https://archive.ics.uci.edu/dataset/447/condition+monitoring+of+hydraulic+systems (CC BY 4.0; preserve citation and attribution).
