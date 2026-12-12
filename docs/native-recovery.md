# Native Windows recovery drill

From the repository root, build the maintained frontend with `npm.cmd run build` and run `.\.venv\Scripts\python.exe -m scripts.project recovery-test`. The configured PostgreSQL 17 client directory needs `psql`, `pg_dump` and `pg_restore`. The test uses the existing native service at `127.0.0.1:5433`, the two configured logins and the installed Chromium browser. Leave loopback ports 8103 and 5103 free while the drill runs. The full `verify` command includes the drill.

The drill migrates a clean, UUID-named schema and verifies the migration ledger on rerun. The browser registers an asset, uploads generated training and inference data, runs the bounded experiment, freezes and promotes two exploratory versions, scores a compatible batch, records separate annotation submission and acceptance, compares a batch and rolls back. An authenticated browser automation session performs the fixture actions; the drill provides no independent human data review.

The worker process is terminated after the first replay prediction commits. A replacement starts while the lease is live and waits for PostgreSQL's clock to expire it. The drill attempts a stale completion while the replacement holds its active lease. It checks that the original prediction survives, every remaining cycle is published once, and the attempt history includes expiration and success. A separate run requests cancellation while replay is active and checks that the committed prefix survives.

## Backup and restore procedure exercised by the drill

1. Stop the test API and worker so the database rows and artifact set are quiescent.
2. Capture a custom-format `pg_dump` scoped to the disposable test schema. The configured migration login is an ordinary owner. The test suspends `FORCE ROW LEVEL SECURITY` for that owner in the disposable source while dumping, then reinstates it. The test never performs this change in the installed development schema.
3. Copy every registered archive, feature file, split manifest and fitted bundle. Verify each content hash against the stored SHA-256. An archive fixture with finalized bytes and a rolled-back transaction has no file pointer or job, so it is excluded from backup.
4. Park the disposable source schema and restore the dump to a fresh schema under its original name. The original name preserves the security-definer function search paths. Restore files into a different artifact directory and reinstate forced RLS before starting the test API. Check the runtime authorization catalog and verify hashes again.
5. Reopen the API and built frontend on the allowed 5103 loopback origin to avoid Windows socket reuse delays on 8103. With the ordinary runtime role, compare saved responses and check cross-tenant permissions. Open the restored report in Chromium and score a new batch from the restored archive and fitted bundle. Verify prediction, probability and explanation parity against the prior run for the same cycles and model.
6. Remove only the schemas and working files created for the drill. The synthetic screenshots and sanitized receipt stay in ignored `logs/`.

The configured migration login lacks `CREATEDB`, confirmed by a read-only PostgreSQL role query. The drill restores into a separate disposable schema on the existing database, with an independent artifact directory. This exercises logical restore and application restart on the native service. The separate-database restore in the shared recovery contract remains pending.

## Validated cycle reads

The signal endpoint authorizes workspace membership before reading a validated cycle and its available original. Its SQL uses the ordinary tenant-scoped login. Archive I/O runs after the transaction closes. The server derives the file path from the tenant and file IDs and verifies the original SHA-256 before parsing. It reuses the validation parser and workspace limits for matrix and exchange archives. Exchange scratch space holds the selected cycle's samples only. One cycle read at a time limits archive processing in the local API.

Native timestamps come from sample index divided by the declared rate. The display cap is 1,500 points per channel by default and the API accepts 100 to 6,000. A dense plot keeps each bucket's observed extrema at their original positions. Model extraction still processes the full native samples. A cycle read returns channel data and duration without source label fields.

## Security and recovery boundaries

| Boundary | Evidence |
| --- | --- |
| Roles, tenant access and replay | The database check uses ordinary application credentials and two disposable tenants. The HTTP suites exercise cross-tenant resource IDs, CSRF, viewer submissions, editor promotion and authorization before replay. |
| Files and input plausibility | The upload suite rejects unsupported declarations and archive paths or expansion beyond the limit. Cycle reads require a validated catalog entry and matching file hash. Backup includes only file keys derived from stored IDs with matching hashes. |
| Concurrent and interrupted work | The registry tests race promotions and final reservations. The worker drill kills the original process and waits for PostgreSQL lease expiry before checking a complete, nonduplicated batch and a rejected stale completion. |
| Physical and review scope | Synthetic data uses exploratory evaluation. Only a separate review decision creates an accepted operational label. The run's browser actions exercise that decision with generated evidence. Independent review and fresh official-data evaluation remain release gates. |

## MVP verification limits

The walkthrough uses generated hydraulic cycles and explicit exploratory evaluation. The official reference importer, member-hash verification, tenant artifact downloads and exports remain open product gates. The registry suite exercises one-time holdout reservations with seeded trusted-provenance fixture metadata. Official-source acquisition and confirmatory results on official data need separate evidence. See [ACCEPTANCE.md](../ACCEPTANCE.md) for the full product gate.

## Verification history

The native verification run recorded in `logs/verify-20261212T100659.207272Z.json` exited 0 on Windows with Python 3.12.10, Node.js 24.18.0, PostgreSQL 17.12 and Chromium 158.0.8127.108. Its 11 steps passed, including 39 backend unit tests and 15 frontend tests. The disposable authorization suite checked all 25 forced-RLS business tables under the ordinary login and checked the installed development privileges read-only. The live validation browser checked invalid units and rates, missing channels, traversal and expansion-limit rejection, refresh, streaming reconnect, cursor resynchronization and polling fallback. The registry, inference, review and monitoring suites ran their browser and HTTP checks.

The first Experiments walkthrough exposed a rendering race. The experiment results and job completion commit in one database transaction, but separate browser requests can arrive in different orders. A completed report now suppresses an older active status for the same job while the status read catches up.

The subsequent full run recorded in `logs/verify-20261212T114820.426140Z.json` passed 11 of 12 steps. The review fixture shared a transaction timestamp across predictions and depended on random IDs to leave rows after the acknowledgement cursor. Fixed fixture IDs keep that test deterministic and preserve the status transition and cursor assertions. The isolated `review-test` then passed.

In the same full run, `logs/s11-recovery-20261212T114555.605074Z.json` recorded a four-prediction replay recovered in 60.78 seconds, one prediction retained after cooperative cancellation and a rejected stale completion during the replacement's live lease. The drill matched seven saved API responses, seven stored artifact hashes and four restored predictions with probabilities and explanations. The rolled-back upload had recoverable bytes but no committed pointer, so the backup excluded it. The Chromium captures exposed hard word breaks in mobile candidate names. The candidate scores now use the workbench's responsive table rows, with a browser check for the per-row metric labels after reloading the saved result at 390 px.

The final rerun on 12 December 2026 passed all 12 steps in `logs/verify-20261212T115626.149796Z.json`, including the corrected review suite and the full browser walkthrough on the built app. `logs/s11-recovery-20261212T115348.014663Z.json` records 12 Chromium screenshots, a four-prediction replay recovered in 48.44 seconds, one prediction preserved after cancellation and rejection of a stale completion during the active replacement lease. The signal route refused a modified test archive and returned the same samples when its original bytes were restored. The backup drill verified seven file hashes and 25 forced-RLS tables, matched seven saved API responses and reproduced four predictions with their probabilities and explanations. The receipt retains the dump, source, split and frozen artifact hashes. The screenshots and receipts stay in ignored local storage.
