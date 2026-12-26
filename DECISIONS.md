# sentinel-signals decisions

Record a decision when it changes an important trade-off. Use date, context, alternatives, choice, reason, consequences and evidence. Prefer a short ADR under docs/adr for durable architecture decisions. Do not fabricate historical decisions or rewrite failures as planned successes.

Initial intended choices are in SPEC.md and shared/CONVENTIONS.md. Exact versions become decisions only after compatibility is verified.

## 2026-12-01 · S00 uses native tools for runtime checks

The foundation needs to verify the existing PostgreSQL service before schema integration. The project CLI uses Python's standard library and the configured PostgreSQL 17 `psql` client for read-only probes. A PostgreSQL driver and the application server belong to the tasks that need authenticated transactions and API routes. This lets the foundation verify live connectivity without adding package dependencies or touching database state. The Node build packages the dependency-free health client. Tool and server versions, command results, and remaining application gates are recorded in [S00 verification](docs/test-results.md#s00-native-foundation).

## 2026-12-01 · S01 uses disposable schemas and a private identity gateway

The configured migration login can create schemas inside `sentinel_dev`. Schema-scoped verification lets the project apply the full chain and use the existing runtime login without provisioning another database. The local migration runner verifies the provisioned baseline hashes and keeps its migration history in a separate ledger.

A schema-owner function gives the runtime login a narrow way to verify session digests and active membership while keeping identity records private. Route code chooses a permission level and runs its SQL in the same transaction. RLS and composite foreign keys then enforce row isolation for that transaction. [Verification results](docs/test-results.md#s01-migrations-and-tenant-security)

## 2026-12-01 · S03 separates the shell and fixture entry points

The shell needs browser coverage before authenticated API routes exist. The Vite development server exposes a separate test entry that supplies synthetic records to the shared components. The production entry supplies a disconnected state, and the build excludes the fixture entry and its data. A frontend-specific dependency lock supports the existing CI workflow and preserves the root lock. The component tests use an installed Chromium browser to verify native focus, progress semantics and responsive layout. [Frontend verification](docs/frontend-shell.md)

## 2026-12-02 · S04 commits validation and replay state together

Uploads finalize local archive bytes before creating their database pointers. Validation runs in a supervised child after the worker commits its lease. The worker reaps the child before recording cancellation or making a timed-out job eligible for retry. The completion transaction fences by lease and commits cycle findings, dataset and file status, job results and the event together. Tenant event writers serialize before taking an event ID so reconnect cursors follow commit order. The browser rereads authorized resource state on events and polls during interruptions. [Validation lifecycle](docs/validation-workbench.md)

## 2026-12-04 · S05 binds split inputs to a ZIP and groups exact cycle copies

Cycle keys join samples and labels within one ZIP. Split construction also checks the ZIP digest and format because distinct archives can reuse the same row keys. The canonical signal hash groups identical native anchor samples across copies, independent of the ZIP digest. Use the digest to identify the input and the canonical hash to enforce partition boundaries and support the future exposure ledger. [Feature and split verification](docs/features-and-splits.md#verification)

Loading a split reproduces the canonical JSON from the same validated inputs and declared options. This binds the ordering, class counts, predictor names and scientific limitations to the saved artifact. An assignment digest identifies those bytes. The exposure ledger governs eligibility for release evaluation. [Evaluation protocol](ML_EVALUATION.md#stable-exposure-and-evaluation-bundles)

## S06 gives the fitter a development-only projection

The supervised child receives a private projection prepared after the split audit and exposure write. A development projection keeps holdout rows out of candidate fitting and fold scoring, including the full-development refit. Local JSON bundles store learned numeric state with lineage, which keeps candidate data inspectable without running a deserializer that instantiates Python objects. PostgreSQL publishes all candidate records under the active lease after the worker finalizes their files. A crash between those steps can leave an unreferenced local file. [Artifact and evaluation details](docs/development-experiments.md)

## Tie review and deployment to an immutable release

A release evaluation reserves canonical holdout groups in the transaction that queues the bundle. Retrying reuses the frozen request and preserves its reservations. Sealing access during a retryable failure closes the interval where inspection could expose the same outcomes before the worker resumes. An asset activation records the original evaluation ID. Promotion and rollback append a new activation and retire the current row in one transaction, preserving the original model, evaluation and owner decisions. [Model registry](docs/model-registry.md)

## S08 pins inference to an activation and persists replay publication

The submission transaction pins the current activation so a later promotion cannot mix models within one batch. Each paced publication commits the prediction, progress and job event together. Final publication also records job success under the same lease in the same transaction. A replacement worker resumes the committed source-key prefix and honors the interval measured from the last application publication. Model explanations persist with their prediction so refresh, reconnect and promotion preserve their association. [Serving design](docs/local-inference.md)

## S09 keeps acknowledgement and annotation acceptance separate

A rerun can make a new prediction for a cycle that already has inspection evidence. Storing one label on each prediction would duplicate that evidence and could produce conflicting accepted targets for the same cycle. Acknowledgement stays on the specific prediction. The accepted label is a reviewed annotation on the persisted cycle, with an immutable source and an explicit correction chain. The existing tenant event lock serializes decisions with their audit and idempotency records. [Review design and verification](docs/annotation-review.md)

## S10 makes measured results immutable snapshots

Label corrections can change the evidence available for a monitoring batch. Saving a snapshot with an as-of timestamp preserves the figures an operator saw and leaves later comparisons free to use newer measured acceptances. Review history can span a batch and its replay. Monitoring therefore follows the latest accepted annotation originating from measured inference, including an acceptance later superseded only by replay. Simulation reports inherit their batch scope in the database and keep the optional feature offset inside the comparison job. [Monitoring methods and verification](docs/monitoring.md)

## S11 restores the database and file set together

The recovery drill stops the API and worker before backup so metadata and immutable files describe the same application state. The custom-format database dump and referenced files are restored into a clean disposable schema and a separate artifact directory. Restoring under the original disposable schema name preserves the security-definer search paths. The drill checks forced RLS and ordinary runtime access before reopening the restored service. A deliberately orphaned upload is excluded by following the stored file catalog. [Native recovery procedure](docs/native-recovery.md)

The dump is captured while the disposable owner can read the source rows, so its schema definitions need the saved `FORCE ROW LEVEL SECURITY` settings reapplied. Applying them after `pg_restore` commits leaves an interruption window with the restored schema in a weaker state. The drill now renders the dump to a private SQL file and applies the dump and saved policy statements in a single `psql` transaction. This needs temporary space for the rendered dump. An injected DDL failure checks that the target schema rolls back before a successful retry. [Native recovery procedure](docs/native-recovery.md)

A snapshot can contain sessions that the user revoked after backup. The restore transaction sets `revoked_at` on copied active sessions, preserves existing revocation timestamps and clears outstanding sign-in challenges. Fresh authentication is required before using a recovered event cursor or idempotency receipt. [Recovery security controls](docs/threat-model.md)

The drill queues inference before backup to exercise continuation of an existing submission. The restored job keeps its pinned deployment and original receipt. The test checks that a replacement worker claims it once and publishes equivalent results using the restored model and archive. [Queued-work recovery](docs/native-recovery.md#queued-work-recovery)

The cycle workbench reads the existing verified original after authorization. This keeps one immutable signal source through backup and restore. The API uses the existing parser, materializes only the selected cycle, and bounds the displayed points per channel. A read still scans the original within the workspace archive limits, so the local API allows one concurrent signal read. [Validated cycle reads](docs/native-recovery.md#validated-cycle-reads)

Split manifests, feature files and fitted model bundles are internal artifacts. The file route checks for an available original attached to a validated, unlabeled exchange dataset. The same rule applies to existing and restored files. The API exposes summary records and lineage digests, and holdout outcome inspection requires the audited owner action. [Evaluation policy](docs/model-registry.md#evaluation-policy)

The original subprocess supervisor relied on its cleanup block, which cannot run after an OS-level worker termination. A first pipe-based check also stalled native NumPy and Arrow imports on Windows. The Windows interpreter now attaches itself to a Job Object before parsing or fitting. The worker holds the owning handle, so the kernel can end the child on worker death even when native code is active. The lease remains authoritative for recovery and publication. [Native recovery procedure](docs/native-recovery.md)

Raw browser downloads require a validated unlabeled exchange archive. An original with source outcomes would otherwise let a workspace member bypass the holdout inspection policy. The prediction CSV uses committed batch rows, frozen lineage and accepted operational labels. Formula-like text is escaped in the CSV while the tenant JSON read retains the original identifiers. [Threat model](docs/threat-model.md)
