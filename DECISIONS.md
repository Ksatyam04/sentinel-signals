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
