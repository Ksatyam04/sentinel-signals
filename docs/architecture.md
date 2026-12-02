# Sentinel Signals architecture

## Implemented foundation

`python -m scripts.project` is the native project entry point. `doctor` validates `.env.local` and the runtime tool versions, then probes the existing PostgreSQL service using the configured runtime and migration logins. `smoke` uses the ordinary runtime login for a read-only query. The probe checks the server address, database, major version and read-only mode. It invokes `psql` with explicit connection settings and time limits. Credentials stay in the child process environment and the commands report sanitized failures.

The S00 same-origin client builds to `dist/health.mjs` as a static module. Vite proxies the `/health/` endpoint namespace to the API. S03 adds a strict TypeScript React shell with nine routes, shared record and async states, job progress, and a lazy-loaded signal workbench. The signal view model takes the cycle duration from its schema profile and the sample times and values from the series. The product entry supplies a disconnected workspace. Original synthetic data enters through a separate, development-only test entry. [Frontend architecture and verification](frontend-shell.md) · [Shared API contract](../shared/COMMON_API.yaml)

## PostgreSQL migrations

`python -m scripts.project migrate` runs one transaction on the configured local database under the migration login. An advisory lock serializes migrations within the target schema. On an empty schema the command applies shared core, domain DDL and 0002 in sequence. It checks the provisioner's shared and domain hashes before applying 0002 to the existing baseline. A project-owned ledger tracks all three source hashes for reruns. The integration suite creates a uniquely named schema inside `sentinel_dev`, grants the runtime login usage, loads synthetic fixture rows and removes the schema when the checks finish. [Shared core](../shared/core.sql) · [Domain schema](../schema.sql) · [Migration 0002](../migrations/0002_tenant_authorization.sql)

## Authorization

The schema owner exposes `sentinel_authorize(session_digest, requested_tenant, operation, csrf_digest, request_key)` to the ordinary runtime login. The gateway verifies an active session, an enabled user, an active membership and the role required by the operation. It returns the verified actor and role and binds `app.tenant_id` locally to the current transaction. Identity tables and migration history are private. The 25 business tables enforce forced RLS and use composite tenant foreign keys for related records.

| Sentinel operation | Minimum role | Requirements |
| --- | --- | --- |
| Authorized reads | Viewer | Active session and membership |
| Keyed workflow writes and separate annotation review | Editor | CSRF digest and Idempotency-Key |
| Release evaluation, promotion, rollback and configuration | Owner | CSRF digest and Idempotency-Key |

Route code selects the capability and calls the gateway with bound parameters before reading a resource or checking for an idempotent replay. Sentinel mutations use `submit`, `review`, `evaluate`, `promote`, `rollback` or `configure` as applicable. The gateway also supports a generic `edit` capability with CSRF for trusted callers. The caller keeps authorization and the resource query in the same transaction and derives resource actor IDs from the returned identity. Browser Origin, cookie handling, token issuance, payload matching for idempotency, per-user recipient filters and workflow transitions belong to the HTTP service. Worker code will enter separate trusted tenant contexts. PostgreSQL custom settings are writable by the runtime login, so that login is reserved for server-owned, parameterized SQL.

## Offline archive validation

`backend.app.archives.parse_archive` opens an immutable local file, checks ZIP metadata against quotas and streams text members directly. Exchange validation tracks sample coverage in a compact bitmap per cycle and channel. The matrix parser processes one sensor member at a time and associates source metadata with its documented row identity. The function returns validated cycle metadata only after a complete scan. An invalid archive raises structured findings, including a cycle key and channel when known. Filesystem failures propagate to the caller for technical retry.

`backend.app.compatibility` owns the native profile and checks the supplied model's channel requirements and extractor version. The parser exposes source declarations and source labels for the authorized ingestion layer to use. Verified reference status requires the trusted importer, and accepted operational labels require human review. The next integration milestone connects the parser to a leased validation job and persists its results through the tenant gateway. [Input formats and verification](archive-validation.md)

## Product design

```mermaid
flowchart LR
    Archive --> Validation --> Features --> Evaluation --> Serving
```

The planned API and worker use PostgreSQL for tenant state, job leases and events. The scientific contract governs the pump-leakage target, development-only model selection, frozen evaluations and human-reviewed labels. This checkpoint verifies database authorization and isolation using synthetic fixture metadata. The evaluation and human review workflows retain their original requirements. [Product specification](../SPEC.md) · [Evaluation protocol](../ML_EVALUATION.md)
