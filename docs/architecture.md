# Sentinel Signals architecture

## Implemented foundation

`python -m scripts.project` is the native project entry point. `doctor` validates `.env.local` and the runtime tool versions, then probes the existing PostgreSQL service using the configured runtime and migration logins. `smoke` uses the ordinary runtime login for a read-only query. The probe checks the server address, database, major version and read-only mode. It invokes `psql` with explicit connection settings and time limits. Credentials stay in the child process environment and the commands report sanitized failures.

The same-origin health client builds to `dist/health.mjs`. Vite proxies `/health/` and `/api/` to FastAPI, which also serves the built React bundle. The product restores a cookie session and loads workspace assets, datasets and validation jobs. The separate development fixture entry exercises shared record states, navigation and the native-time signal view. [Frontend architecture and verification](frontend-shell.md) · [S04 validation workbench](validation-workbench.md)

## PostgreSQL migrations

`python -m scripts.project migrate` runs one transaction on the configured local database under the migration login. An advisory lock serializes migrations within the target schema. On an empty schema the command applies shared core, domain DDL, then migrations 0002 through 0007 in sequence. It checks the provisioner's shared and domain hashes before adopting an existing baseline. A project-owned ledger tracks each source hash. The integration suites create uniquely named schemas inside `sentinel_dev`, grant runtime usage, load synthetic fixtures and remove the schemas when the checks finish. [Monitoring migration](../migrations/0007_monitoring.sql)

## Authorization

The schema owner exposes `sentinel_authorize(session_digest, requested_tenant, operation, csrf_digest, request_key)` to the ordinary runtime login. The gateway verifies an active session, an enabled user, an active membership and the role required by the operation. It returns the verified actor and role and binds `app.tenant_id` locally to the current transaction. Identity tables and migration history are private. The 25 business tables enforce forced RLS and use composite tenant foreign keys for related records.

| Sentinel operation | Minimum role | Requirements |
| --- | --- | --- |
| Authorized reads | Viewer | Active session and membership |
| Keyed workflow writes and separate annotation review | Editor | CSRF digest and Idempotency-Key |
| Release evaluation, promotion, rollback and configuration | Owner | CSRF digest and Idempotency-Key |

Route code selects the capability and calls the gateway with bound parameters before reading a resource or checking for an idempotent replay. Validation and freeze use `submit`. Release evaluation, promotion and rollback use separate owner capabilities. The caller keeps authorization and the resource query in one transaction and derives actor IDs from the returned identity. Migration 0003 provides narrowly scoped sign-in and session functions. The HTTP service handles exact loopback origins, cookies, CSRF and idempotency payload matching. The trusted local worker assigns its own transaction-local tenant scope. PostgreSQL custom settings are writable by the ordinary runtime login, so that login is reserved for server-owned, parameterized SQL.

## Serving and paced local replay

The editor submission transaction checks compatibility and pins the asset's current frozen deployment. A supervised child checks the archive hash and computes native features and predictions with the frozen numerical state. The leased worker publishes either a transaction containing the full batch or one completed replay cycle per transaction. PostgreSQL stores the last publication time, the unique batch/cycle identity and job progress. Job events commit with each publication, including the success event with the final prediction, so the UI can refetch durable state on reconnect. [Inference and replay](local-inference.md)

## Prediction review

Acknowledgement belongs to a prediction. Human labels and their request history belong to its persisted cycle, so rerunning inference on that cycle shares the review history. Submissions start pending. A separate decision records the reviewer, time and reason. Acceptance resolves the request, and any previously accepted annotation points to its replacement. Tenant-scoped composite foreign keys enforce cycle identity, while an annotation trigger guards provenance. Each review write commits its idempotency receipt, audit event and tenant refresh event together. [Review workflow and storage](annotation-review.md)

## Monitoring snapshots

The monitoring job pins a completed inference batch and the selected frozen reference model. A composite foreign key ties report scope to the persisted batch. The worker snapshots prediction and review records in PostgreSQL and computes unit-labeled distributions in a supervised child outside the database transaction. It verifies input hashes and uses the reference model's development assignments to select the sample. The parent publishes the report and a job success event together under the current lease. The browser reloads report state on job events and on polling fallback. [Monitoring methods and verification](monitoring.md)

## Offline archive validation

`backend.app.archives.parse_archive` opens an immutable local file, checks ZIP metadata against quotas and streams text members directly. Exchange validation tracks sample coverage in a compact bitmap per cycle and channel. The matrix parser processes one sensor member at a time and associates source metadata with its documented row identity. The function returns validated cycle metadata only after a complete scan. An invalid archive raises structured findings, including a cycle key and channel when known. Filesystem failures propagate to the caller for technical retry.

`backend.app.compatibility` owns the native profile and checks channel requirements. The validation worker checks the parsed archive against the selected profile and persists outcomes with its current lease. Source labels remain private source metadata. Verified reference status requires the trusted importer, and accepted operational labels require human review. [Input formats and verification](archive-validation.md) · [Validation lifecycle](validation-workbench.md)

## Product design

```mermaid
flowchart LR
    Archive --> Validation --> Features --> Split
    Split --> Development["Development folds"] --> Fitter --> Candidates --> Freeze["Frozen model"]
    Split --> Holdout["Sealed final holdout"] --> Evaluate["Release evaluation"]
    Freeze --> Evaluate --> Registry["Asset deployments"] --> Serving["Frozen-model inference"]
    Validation --> Serving --> Predictions["Persisted predictions and explanations"]
```

The API and worker use PostgreSQL for tenant state, job leases and events. The feature job reopens the validated ZIP under a supervised child and stores its ordered unit-labeled predictors as Parquet. The split audit checks lineage and canonical native-cycle groups before saving assignment bytes. The worker verifies those bytes, records development-group exposure, and supplies only development predictors and labels to the fitter. Fits run outside database transactions. Job progress reflects completed fits, and publication commits candidate metadata, artifact pointers and the success event under the current lease. Release evaluation and human-reviewed labels retain their separate gates. [Development experiments](development-experiments.md) · [Evaluation protocol](../ML_EVALUATION.md)

The release API binds a checksummed job bundle to a frozen model, evaluation source, feature set and split. Canonical group locks and the exposure ledger keep development, inspection and final reservations consistent across copies. The supervised scorer reads fitted numeric state and publishes measured results under the current lease. The tenant event lock serializes activation changes, and a partial unique index enforces one active row per asset. Rollback appends a new activation with the historical model and evaluation. [Registry transactions](model-registry.md)

The Experiments browser route submits the same feature, split and fit operations as the tenant API. The URL keeps the selected dataset, split, job and experiment available after refresh. Results link fitted candidates to the registry and display development-fold metrics from the persisted report.

Dataset details link validated cycles to the live signal workbench. The API authorizes and resolves the catalog record inside a scoped transaction, then verifies and reads the immutable archive after the transaction closes. Display reduction keeps native sample times and units. [Cycle read contract](native-recovery.md#validated-cycle-reads)

The dataset attachment uses the same authorization and digest checks. It exposes an original ZIP only when validation recorded each exchange cycle as unlabeled. Labeled source outcomes go through the owner inspection and exposure ledger. The inference CSV reads the batch and its ordered predictions under tenant scope, includes the pinned model and dataset lineage and exports accepted operational labels in their own column.

Recovery needs both the PostgreSQL records and the immutable files they reference. The native drill snapshots a quiescent disposable schema and copies its referenced artifacts by validated key and digest. PostgreSQL loads the dump, restores forced row-level security, revokes copied sessions and clears pending sign-in challenges in one transaction. If policy setup fails, the target schema rolls back and the application stays stopped. After the successful retry, the API and worker use the restored copies and the ordinary runtime login. After signing in again, a user can reconnect from a saved event cursor or resubmit an authorized request to recover its original receipt. [Native recovery drill](native-recovery.md)

The worker supervises the fitting process outside the database transaction. On Windows, a Job Object ties each validation and model subprocess to its worker. The worker checks the lease and cancellation after a child exits, then finalizes temporary files and publishes metadata under the current lease. If an actor cancels the job while files are being finalized, the publication transaction can still reject it. Development exposure remains recorded because the subprocess had access to those cycles. [Development experiment workflow](development-experiments.md)
