# Sentinel Signals

Local industrial sensor analysis with reproducible model evaluation and serving.

## Native Windows setup

The AI-assisted reference implementation includes the native command foundation, PostgreSQL migrations, a tenant authorization gateway and offline hydraulic archive validation. [Implementation status](STATUS.md)

Use Python 3.12, Node.js 24 LTS with npm, Git, and the PostgreSQL 17 `psql` executable on `PATH`. This checkpoint has no Python or npm package dependencies. It uses the existing native service at `127.0.0.1:5433/sentinel_dev`. The application contract reserves loopback ports 8103 for the API and 5103 for the frontend.

Use the existing `.env.local`. For a fresh checkout, copy `.env.example` to `.env.local` and supply the existing, separate runtime and migration logins as `DATABASE_URL` and `MIGRATION_DATABASE_URL`. Use one unquoted `KEY=value` per line, with URL-encoded credentials and no URL options. Keep both logins private. Git ignores `.env.local`, `dist/`, and `logs/`.

```powershell
python -m scripts.project doctor
python -m scripts.project migrate
python -m scripts.project db-test
python -m scripts.project verify
```

The migration login needs to own the application objects and have permission to create the disposable verification schema in `sentinel_dev`. The runtime login needs schema usage and must be separate from the object owner, with no schema creation rights, superuser privileges, or RLS bypass.

```powershell
python -m scripts.project test
python -m scripts.project smoke
```

| Command | Behavior |
| --- | --- |
| `doctor` | Checks tool versions, Git ignore status, and read-only connections with both configured PostgreSQL logins. |
| `test` | Runs the Python command and archive-validation tests and the Node health client tests using synthetic inputs. |
| `smoke` | Sends a read-only query to the configured database using the ordinary runtime login. |
| `migrate` | Applies shared core, the domain schema and migration 0002 in order on an empty schema. On the provisioned development baseline, verifies both baseline hashes before applying 0002. A rerun checks the migration ledger. |
| `db-test` | Applies and reruns migrations in a disposable schema in `sentinel_dev`, checks two synthetic tenants and three roles through the runtime login, then checks the installed privileges in `public` read-only. |
| `verify` | Runs the native checks, frontend build and live database verification. Records exit codes, source hashes and artifact paths in the ignored `logs/verify-s01-*.json`. |
| `seed`, `serve`, `worker` | Require their respective backend modules and currently exit 1. |

`npm.cmd test` and `npm.cmd run build` run the standalone client checks and build on Windows. The build produces `dist/health.mjs`, a same-origin client for the shared `/health/live` and `/health/ready` routes. Its unit tests use synthetic responses. HTTP routes, the worker, browser workflows and scientific evaluation have their own release criteria. [Acceptance criteria](ACCEPTANCE.md)

## Offline archive validation

Run `python -m unittest backend.tests.test_archives -v` from the repository root with Python 3.12. The tests generate labeled synthetic exchange and matrix ZIPs and verify the parser and compatibility rules without a PostgreSQL connection or local configuration.

The parser reads a staged local ZIP and returns the validated native channel schema and cycle metadata, or structured rejection findings. Both formats use 60-second cycles with the five required starting channels. Model compatibility also checks the exact feature extractor version and reports the physical-domain warning separately. Browser upload, persisted validation jobs and verified UCI import are later milestones. [Archive format, fixtures and verification](docs/archive-validation.md)

## Project documentation

- [Architecture](docs/architecture.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Latest test results](docs/test-results.md)
