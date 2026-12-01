# sentinel-signals decisions

Record a decision when it changes an important trade-off. Use date, context, alternatives, choice, reason, consequences and evidence. Prefer a short ADR under docs/adr for durable architecture decisions. Do not fabricate historical decisions or rewrite failures as planned successes.

Initial intended choices are in SPEC.md and shared/CONVENTIONS.md. Exact versions become decisions only after compatibility is verified.

## 2026-12-01 · S00 uses native tools for runtime checks

The foundation needs to verify the existing PostgreSQL service before schema integration. The project CLI uses Python's standard library and the configured PostgreSQL 17 `psql` client for read-only probes. A PostgreSQL driver and the application server belong to the tasks that need authenticated transactions and API routes. This lets the foundation verify live connectivity without adding package dependencies or touching database state. The Node build packages the dependency-free health client. Tool and server versions, command results, and remaining application gates are recorded in [S00 verification](docs/test-results.md).
