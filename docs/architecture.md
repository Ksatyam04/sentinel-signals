# Sentinel Signals architecture

## Implemented foundation

`python -m scripts.project` is the native project entry point. `doctor` validates `.env.local` and the runtime tool versions, then probes the existing PostgreSQL service using the configured runtime and migration logins. `smoke` uses the ordinary runtime login for a read-only query. The probe checks the server address, database, major version and read-only mode. It invokes `psql` with explicit connection settings and time limits. Credentials stay in the child process environment and the commands report sanitized failures.

The S00 frontend artifact is a reusable same-origin HTTP module for the health routes in [the shared API contract](../shared/COMMON_API.yaml). The build validates the module's JavaScript syntax and copies it to `dist/health.mjs`. API endpoints and a React application are later milestones.

The command layer reserves `backend.app.migrate`, `backend.app.seed`, `backend.app.serve` and `backend.app.worker` as module entry points. Each launcher requires its module and propagates the process exit code. The migrations will apply shared core before the Sentinel domain schema. S01 owns role grants, tenant isolation and schema tests. [Shared core](../shared/core.sql) · [Domain schema](../schema.sql)

## Product design

```mermaid
flowchart LR
    Archive --> Validation --> Features --> Evaluation --> Serving
```

The planned API and worker use PostgreSQL for tenant state, job leases and events. The scientific contract governs the pump-leakage target, development-only model selection, frozen evaluations and human-reviewed labels. S00 did not ingest data, fit a model, or consume a holdout. [Product specification](../SPEC.md) · [Evaluation protocol](../ML_EVALUATION.md)
