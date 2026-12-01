# Interface specification

## Navigation and common behavior

Use a persistent sidebar: Overview, Assets, Datasets, Experiments, Models, Review, Monitoring, Jobs and Settings. A workspace selector and signed-in role are always visible. A compact status strip reports API/worker availability; a stopped worker shows “Queued; worker unavailable,” never false training progress. All screens support keyboard access, visible focus, labeled controls and readable contrast. Use explicit text with status colors.

Every data screen has loading, empty, populated, stale/reconnecting, permission-denied and failure states. Empty screens explain the next permitted action. Preserve filters in the URL. Refresh must recover state from the server. Network errors retain unsent form data, distinguish retryable failures and provide request IDs. Never convert a failed request into a success toast.

## Screens and exact workflows

| Screen | Required content and interaction | Important states |
|---|---|---|
| Overview | Asset count, active deployments, open review items, actual job queue and recent completed batches; each number links to its filtered records | No imported data; incomplete setup; measured/simulation badges |
| Assets | Searchable table; create/edit metadata; detail tabs for datasets, predictions, deployment and history | Archived asset; no active model; incompatible candidate |
| Dataset import | Source selection, file drop zone, manifest preview, validation job, findings, confirmation of usable cycles | Uploading bytes; validating; valid; invalid; quarantined; cancelled |
| Cycle workbench | Select cycle, plot native-rate channels with units, inspect extracted features, compare prediction and accepted annotation | Feature job pending; missing channel; out-of-domain warning; no accepted label |
| Experiments | Dataset/split/profile selector, permitted candidate settings, run history, development comparison, mistake explorer | Insufficient class support; final split locked; resource budget exceeded |
| Models | Candidate comparison, immutable version detail, artifact/source/split hashes, freeze, release evaluation, promote and rollback | No evaluation; development-only; confirmatory; exploratory; inactive/active |
| Review | Prioritized prediction list; detail with signals, explanation, acknowledgement, label request and annotation trail | Acknowledged but unlabeled; submitted label; accepted/rejected label |
| Monitoring | Choose actual asset/batch/reference; missingness, validation counts, distribution comparison, label-backed metrics | Too few samples; no labels; schema mismatch; simulation excluded |
| Jobs | Filter by state/type; real stages, elapsed time, resource measurements, events, cancellation and permitted retry | Queued, leased, running, recovering, succeeded, failed, cancelled |

### Import

Step 1 selects official reference or supported local archive. Show format, channel requirements, data handling and configured limits before upload. Step 2 previews declared schema and provenance without claiming compatibility. Step 3 starts asynchronous validation, showing sampled findings immediately when persisted. Step 4 lists accepted/quarantined cycles, exact rejection reasons and available next actions. A wrong unit is an actionable error, not an automatic conversion. Server-side validation remains authoritative even if the browser validates first.

### Experiment and registry

Default to the small approved candidate list and CPU budget. Advanced fields are collapsed and validated against a narrow allowlist. Show split counts before training. Final evaluation has a visible “Consumes this holdout for this frozen release” explanation and requires the appropriate role. Promotion displays the candidate version, scope, evaluation status and reason field. Rollback previews the previous version and records a new deployment event; it never erases history.

### Replay and review

Replay controls are Start, Pause display, Resume display and Cancel job. “Pause display” must not pretend to stop persisted background inference; separate display controls from server cancellation. Label the source as completed cycles and explain that cycle order is not verified operating chronology. Predictions show class, model revision, input compatibility and confidence limitations. Explanations use coefficient contributions or tested perturbation sensitivity, with units and a “not causal evidence” note.

Acknowledgement opens a short note field and records the actor/time. Label request captures the question and requested evidence. Submitted labels show their source; accepting a label requires a distinct review action. The UI never turns a prediction into ground truth automatically.

## Charts, exports and responsive layout

Signal x-axes use seconds within a cycle, never invented calendar timestamps. App activity charts use ingestion or review timestamps and say so. Monitoring histograms display sample counts and reference versions. Simulation controls live on a separate tab with a permanent banner. Tables offer a usable narrow-screen card view. Exports carry provenance, model/split identifiers and limitations. A recorded demo must show upload, real job completion, prediction review and model rollback; static mock screens cannot satisfy release acceptance.
