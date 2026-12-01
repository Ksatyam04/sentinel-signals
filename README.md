# Sentinel Signals

Local industrial sensor analysis with reproducible model evaluation and serving.

## Native Windows foundation

Sentinel Signals has an AI-assisted S00 command and runtime foundation. The application, tenant migrations, and evaluation workflows are tracked as later work in [STATUS.md](STATUS.md).

Use Python 3.12, Node.js 24 LTS with npm, Git, and the PostgreSQL 17 `psql` executable on `PATH`. The foundation has no Python or npm package dependencies. It checks the existing native service at `127.0.0.1:5433/sentinel_dev`. The application contract reserves loopback ports 8103 for the API and 5103 for the frontend.

Use the existing `.env.local`. For a fresh checkout, copy `.env.example` to `.env.local` and supply the existing, separate runtime and migration logins as `DATABASE_URL` and `MIGRATION_DATABASE_URL`. Use one unquoted `KEY=value` per line, with URL-encoded credentials and no URL options. Keep both logins private. Git ignores `.env.local`, `dist/`, and `logs/`.

```powershell
python -m scripts.project doctor
python -m scripts.project test
python -m scripts.project smoke
python -m scripts.project verify
```

| Command | Behavior |
| --- | --- |
| `doctor` | Checks tool versions, Git ignore status, and read-only connections with both configured PostgreSQL logins. |
| `test` | Runs the Python command regressions and Node health client tests using synthetic inputs. |
| `smoke` | Sends a read-only query to the configured database using the ordinary runtime login. |
| `verify` | Runs the S00 checks and builds the health client. After the runtime preflight succeeds, it records completed checks, source contract hashes and artifact paths in `logs/verify-s00-*.json`. |
| `migrate`, `seed`, `serve`, `worker` | Dispatch to their respective backend modules when available. Each currently exits 1 and identifies the missing module. |

`npm.cmd test` and `npm.cmd run build` run the standalone client checks and build on Windows. The build produces `dist/health.mjs`, a same-origin client for the shared `/health/live` and `/health/ready` routes. Its unit tests use synthetic responses. The S00 suite covers command and database connectivity behavior. Application integration and release acceptance are tracked in [ACCEPTANCE.md](ACCEPTANCE.md).

## Project documentation

- [Architecture](docs/architecture.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Latest test results](docs/test-results.md)
