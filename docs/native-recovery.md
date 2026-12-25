# Native Windows recovery drill

From the repository root, build the maintained frontend with `npm.cmd run build` and run `.\.venv\Scripts\python.exe -m scripts.project recovery-test`. The configured PostgreSQL 17 client directory needs `psql`, `pg_dump` and `pg_restore`. The test uses the existing native service at `127.0.0.1:5433`, the two configured logins and the installed Chromium browser. Leave loopback ports 8103 and 5103 free while the drill runs. The full `verify` command includes the drill.

The drill migrates a clean, UUID-named schema and verifies the migration ledger on rerun. The browser registers an asset, uploads generated training and inference data, runs the bounded experiment, freezes and promotes two exploratory versions, scores a compatible batch, records separate annotation submission and acceptance, compares a batch and rolls back. An authenticated browser automation session performs the fixture actions; the drill provides no independent human data review.

The worker process is terminated after the first replay prediction commits. A replacement starts while the lease is live and waits for PostgreSQL's clock to expire it. The drill attempts a stale completion while the replacement holds its active lease. It checks that the original prediction survives, every remaining cycle is published once, and the attempt history includes expiration and success. A separate run requests cancellation while replay is active and checks that the committed prefix survives.

The drill also cancels a development experiment after the supervised subprocess completes a real fit step. It checks for a terminal cancellation, an empty model result, scratch cleanup and retained development exposure. The worker checks for cancellation and renews its lease after the child exits and before finalizing any files. The database transaction still fences publication against cancellation or lease loss during finalization.

On Windows, the archive parser and model-processing interpreter join a Job Object before doing work. The supervisor holds the owning handle, so the operating system ends the subprocess when the worker dies. On other platforms, a private pipe signals worker exit. Normal cancellation and deadlines still reap the subprocess before publication or retry. A process regression kills the supervisor and checks that the child releases its inherited output pipe within five seconds. A second check imports the native model dependencies under supervision and observes a normal exit.

## Backup and restore procedure exercised by the drill

1. Stop the source worker, submit a batch that pins the rollback activation, and verify that it is queued with no predictions. Stop the source API so the database rows and artifact set are quiescent.
2. Capture a custom-format `pg_dump` scoped to the disposable test schema. The configured migration login is an ordinary owner. The test suspends `FORCE ROW LEVEL SECURITY` for that owner in the disposable source while dumping, then reinstates it. The test never performs this change in the installed development schema.
3. Copy every registered archive, feature file, split manifest and fitted bundle. Verify each content hash against the stored SHA-256. An archive fixture with finalized bytes and a rolled-back transaction has no file pointer or job, so it is excluded from backup.
4. Park the disposable source schema in the default mode. Render the dump to a private SQL file and load it under the original schema name to preserve security-definer search paths. Apply the forced RLS settings, revoke the copied sessions and clear pending sign-in challenges in the same `psql --single-transaction` invocation with `ON_ERROR_STOP=1`. The drill first uses an invalid policy statement and checks that the database has no target schema after rollback. It then retries with the correct statements. Use the independent restored artifact directory, check the runtime authorization catalog and verify hashes before starting the test API.
5. Reopen the API and built frontend on the allowed 5103 loopback origin to avoid Windows socket reuse delays on 8103. Check that copied sessions are denied by the identity, SSE and holdout inspection routes and that a pending sign-in challenge is rejected. Sign in again and compare the saved API responses. Resume the SSE stream from the saved cursor and compare the next event with the original. Check that another tenant cannot subscribe to the restored stream and that using the cursor in its own stream returns a resynchronization notice. Replay an inference submission to retrieve its saved receipt. Verify that a viewer or an editor missing CSRF receives a denial and that a changed payload under the original key returns a conflict.
6. Read the pre-backup job in its original queued state and retry the submission with its original key. Verify that the receipt and pinned rollback activation survived. Start the restored worker and check that it claims the job once, advances the SSE sequence and produces the same classes, probabilities and explanations for all four cycles. In Chromium, open the restored report and confirm the recovered batch succeeded and offers its prediction export.
7. Recheck the consumed split and confirm that the labeled training archive still lacks a download link and returns 404 on a direct read. Replay the owner's audited holdout inspection with the original key and verify that viewer, editor and missing-CSRF requests are denied. Create a new split with a different seed. Its confirmatory request must receive `HOLDOUT_ALREADY_EXPOSED` even though the new split record is sealed. The receipt keeps the new assignment digest and rejection code. It omits the inspection labels.
8. Append generated events to the restored tenant to exercise the replay window boundary. The oldest in-window cursor still delivers its successor. One more event moves that cursor outside the latest 1,000 events. Its PostgreSQL row still exists, and the stream instead returns `resync_required` with the latest cursor.
9. Remove only the schemas and working files created for the drill. The synthetic screenshots and sanitized receipt stay in ignored `logs/`.

Read-only PostgreSQL catalog checks confirmed that both configured logins lack `CREATEDB` and cannot connect to a dedicated restore database. The default drill restores a disposable schema on the existing database with an independent artifact directory. The separate-database mode uses the same service and already configured roles. It checks PostgreSQL 17, the named empty target, and migration-role schema creation access before creating its source fixture.

## Validated cycle reads

The signal endpoint authorizes workspace membership before reading a validated cycle and its available original. Its SQL uses the ordinary tenant-scoped login. Archive I/O runs after the transaction closes. The server derives the file path from the tenant and file IDs and verifies the original SHA-256 before parsing. It reuses the validation parser and workspace limits for matrix and exchange archives. Exchange scratch space holds the selected cycle's samples only. One cycle read at a time limits archive processing in the local API.

Native timestamps come from sample index divided by the declared rate. The display cap is 1,500 points per channel by default and the API accepts 100 to 6,000. A dense plot keeps each bucket's observed extrema at their original positions. Model extraction still processes the full native samples. A cycle read returns channel data and duration without source label fields.

## Security and recovery boundaries

| Boundary | Evidence |
| --- | --- |
| Roles, tenant access and replay | The database check uses ordinary application credentials and two disposable tenants. The HTTP suites exercise cross-tenant resource IDs, CSRF, viewer submissions, editor promotion and authorization before replay. The upload check sends a non-multipart body with missing or invalid CSRF or a missing idempotency key to verify rejection before multipart parsing. |
| Files, exports and input plausibility | The upload suite rejects unsupported declarations and archive paths or expansion beyond the limit. Cycle reads require a validated catalog entry and matching file hash. Raw download requires a validated unlabeled exchange archive. The prediction CSV uses tenant authorization and escapes spreadsheet-formula text. Backup includes only file keys derived from stored IDs with matching hashes. |
| Concurrent and interrupted work | The registry tests race promotions and final reservations. The worker drill kills the original process and waits for PostgreSQL lease expiry before checking a complete, nonduplicated batch and a rejected stale completion. |
| Physical and review scope | Synthetic data uses exploratory evaluation. Only a separate review decision creates an accepted operational label. The run's browser actions exercise that decision with generated evidence. Independent review and fresh official-data evaluation remain release gates. |

## MVP verification limits

The walkthrough uses generated hydraulic cycles and explicit exploratory evaluation. The registry suite exercises one-time holdout reservations with seeded trusted-provenance fixture metadata. The product still needs a trusted reference importer with source and member hash verification. The configured native service needs a provisioned test database to repeat the separate-database drill there. The [fixture dataset and model cards](development-experiments.md#model-and-dataset-cards) describe the generated inputs, measured results and physical limits. See [ACCEPTANCE.md](../ACCEPTANCE.md) for the full product gate.

| MVP criteria | Native verification |
| --- | --- |
| 1, 3–4 | `doctor`, `smoke`, `db-test`, `validation-test` and `recovery-test` exercise the installed PostgreSQL service, a clean migration, upload findings, persisted progress, reconnect, lease recovery and cancellation. |
| 2 | Ordinary-role checks cover tenant routes and RLS. The drill checks the attachment and prediction export with a viewer, an anonymous client and an account in the other workspace. |
| 5–10 | Feature and split regressions and the experiment, registry, inference, review, monitoring and recovery suites cover the synthetic end-to-end path. The release result remains exploratory. |
| 11 | `registry-test` checks durable exposure across repacking and reseeding, concurrent reservations and a technical retry of the same bundle. Its trusted-provenance rows are generated fixtures. |
| 12 | Upload validation rejects spoofed reference provenance and the recovery drill verifies orphan exclusion. Trusted acquisition and source/member hash verification still need evidence. |
| Shared recovery contract | The dump, restoration and scoring drill runs in an isolated schema with a separate artifact root. Both configured roles lack `CREATEDB` and neither can connect to a second Sentinel database on the installed service. |

The development experiment accepts a single validated training dataset. Mixed-source training has no exercised product path. The OpenAPI contract also describes asset updates, dataset deletion and revalidation, and settings routes that are outside the implemented walkthrough.

The drill restores a quiescent snapshot, including its exposure ledger. An older snapshot can omit later development, inspection or final-evaluation exposure. Confirmatory evaluation after a disaster therefore requires reconciling exposures since that snapshot or using genuinely fresh data.

The worker-supervision investigation first used a pipe reader on Windows. It passed the process-exit probe but stalled feature extraction while native NumPy dependencies were loading. That verification attempt recorded the failed inference stage in `logs/verify-20261225T182625.377136Z.json`. The Windows Job Object implementation passed the native dependency import, kernel termination and standalone Parquet extraction checks.

## Verification history

The native verification run recorded in `logs/verify-20261212T100659.207272Z.json` exited 0 on Windows with Python 3.12.10, Node.js 24.18.0, PostgreSQL 17.12 and Chromium 158.0.8127.108. Its 11 steps passed, including 39 backend unit tests and 15 frontend tests. The disposable authorization suite checked all 25 forced-RLS business tables under the ordinary login and checked the installed development privileges read-only. The live validation browser checked invalid units and rates, missing channels, traversal and expansion-limit rejection, refresh, streaming reconnect, cursor resynchronization and polling fallback. The registry, inference, review and monitoring suites ran their browser and HTTP checks.

The first Experiments walkthrough exposed a rendering race. The experiment results and job completion commit in one database transaction, but separate browser requests can arrive in different orders. A completed report now suppresses an older active status for the same job while the status read catches up.

The subsequent full run recorded in `logs/verify-20261212T114820.426140Z.json` passed 11 of 12 steps. The review fixture shared a transaction timestamp across predictions and depended on random IDs to leave rows after the acknowledgement cursor. Fixed fixture IDs keep that test deterministic and preserve the status transition and cursor assertions. The isolated `review-test` then passed.

In the same full run, `logs/s11-recovery-20261212T114555.605074Z.json` recorded a four-prediction replay recovered in 60.78 seconds, one prediction retained after cooperative cancellation and a rejected stale completion during the replacement's live lease. The drill matched seven saved API responses, seven stored artifact hashes and four restored predictions with probabilities and explanations. The rolled-back upload had recoverable bytes but no committed pointer, so the backup excluded it. The Chromium captures exposed hard word breaks in mobile candidate names. The candidate scores now use the workbench's responsive table rows, with a browser check for the per-row metric labels after reloading the saved result at 390 px.

The final rerun on 12 December 2026 passed all 12 steps in `logs/verify-20261212T115626.149796Z.json`, including the corrected review suite and the full browser walkthrough on the built app. `logs/s11-recovery-20261212T115348.014663Z.json` records 12 Chromium screenshots, a four-prediction replay recovered in 48.44 seconds, one prediction preserved after cancellation and rejection of a stale completion during the active replacement lease. The signal route refused a modified test archive and returned the same samples when its original bytes were restored. The backup drill verified seven file hashes and 25 forced-RLS tables, matched seven saved API responses and reproduced four predictions with their probabilities and explanations. The receipt retains the dump, source, split and frozen artifact hashes. The screenshots and receipts stay in ignored local storage.

On 15 December 2026, `python -m scripts.project verify` exited 0 with all 12 steps passing, including 39 backend unit tests and 15 frontend tests. The run used Windows, PostgreSQL 17.12 and Chromium 158.0.8127.108. The browser exercised the generated workflow from upload through rollback and reopened the restored monitoring report as a viewer. The recovery drill retained 12 screenshots and recovered four unique replay predictions in 54.34 seconds after the worker was terminated. It rejected stale completion during the replacement lease and preserved the one committed prediction after a separate cancellation.

The restore matched 12 saved API responses, verified seven artifact hashes and 25 forced-RLS tables, and reproduced all four predictions with their model probabilities and explanations. A saved SSE cursor resumed and delivered the next job event after restore. The original idempotency key returned its saved receipt for the authorized request, denied a viewer and an editor without CSRF, and rejected a changed request. The new batch used the rollback activation. The source archive integrity check and orphan exclusion also passed. The private receipts are `logs/verify-20261215T075133.380381Z.json` and `logs/s11-recovery-20261215T074902.725357Z.json`.

The 15 December rerun finished with all 12 verification steps passing. The worker recovered four unique predictions after a real termination in 49.22 seconds, rejected stale completion and retained one prediction after replay cancellation. The drill observed a completed fit step, cancelled the development experiment in 6.80 seconds from worker start, retained exposure for 15 development groups and verified that no candidates or scratch files remained. The restored run matched 14 API responses, including the cancelled fit and its job status. It verified eight artifact hashes and 25 forced-RLS tables, reopened the monitoring report in Chromium and reproduced all four predictions, probabilities and explanations. The private receipts are `logs/verify-20261215T090039.591589Z.json` and `logs/s11-recovery-20261215T085744.369343Z.json`. The recovery receipt links 12 local screenshots.

A later standalone recovery run on 15 December passed in Chromium 158.0.8127.108. It took 96.72 seconds from replay submission through recovery of four unique predictions and rejected a stale completion while the replacement owned the lease. Replay cancellation retained one prediction. Fitting cancellation took 8.20 seconds from worker start and retained exposure for 15 development groups with zero published candidates. The restore matched 14 API responses and all four predictions, verified eight artifact hashes and 25 forced-RLS tables, and retained 12 screenshots. The private receipt is `logs/s11-recovery-20261215T113120.691081Z.json`.

## December 21 private artifact download

The native recovery drill passed with the new tenant-scoped download endpoint. The viewer received a byte-identical archive as a no-store attachment. The drill denied anonymous and cross-workspace reads, rejected missing files and failed closed when the archive bytes changed. The restored viewer downloaded the original bytes. The local receipt is logs/s11-recovery-20261221T071953.202965Z.json. The test restored into a disposable schema and a separate artifact directory. A second database is still required for that release gate.

## Dataset workbench attachment

The authenticated dataset page links to the original ZIP only after validation and while its stored file is available. Desktop Chromium downloaded and matched the generated source bytes before backup. At 390 px, the viewer reopened the restored dataset, used the same workbench action and received identical bytes. The recovery receipt is logs/s11-recovery-20261221T072815.976822Z.json. It also records the separate API authorization and integrity checks.

## Separate-database recovery on the native service

Run the existing frontend build and the following check from the repository root when `sentinel_s11_restore` has been provisioned on `127.0.0.1:5433`. Both existing logins need `CONNECT`, and the migration role needs to create a schema in the empty target. The command uses disposable schemas and removes those schemas after the drill.

~~~powershell
npm.cmd run build
python -B -m scripts.project recovery-test --separate-database
~~~

An earlier December 25 run used a separate disposable PostgreSQL 17 instance. It restored from `sentinel_s11_source` to `sentinel_s11_restore`, verified eight artifacts and all 25 forced-RLS tables, reproduced four predictions, and verified a byte-identical download after restore. A deliberately invalid policy restore rolled back before the valid retry. The historical private receipt is `logs/s11-recovery-20261225T164632.619053Z.json`. On the configured native service, `recovery-test --separate-database` exited 1 at its read-only connection check. A read-only catalog probe under both configured logins confirmed that `sentinel_s11_restore` is absent and neither role has `CREATEDB`.

## December 25 native acceptance

`python -m scripts.project verify` exited 0 across all 12 stages, including 39 backend tests and 15 frontend tests. The native run used Windows AMD64, eight logical CPUs, Python 3.12.10, Node.js 24.18.0, PostgreSQL 17.12 and Chromium 159.0.8154.113. A separate startup check rendered the Vite sign-in screen on port 5103 and received HTTP 200 from the readiness proxy to the API on port 8103.

Chromium retained 13 screenshots from the running workbench, including monitoring at 390, 768, 1440 and 1920 px. The drill downloaded a four-row prediction CSV in the workbench before restart and again as a viewer after restore. HTTP checks compared the export bytes, lineage, probabilities and separately accepted label. Anonymous and cross-tenant requests were denied. The eligible original archive matched its stored digest, while direct access to the labeled training archive returned 404.

The replacement worker recovered four unique replay predictions in 48.88 seconds from submission and rejected stale completion during the replacement lease. Cooperative replay cancellation retained one committed prediction. The supervised fit cancellation took 7.16 seconds from worker start after observing a real fit step. It retained 15 development exposures and published zero candidates. The failed policy restore rolled back. The successful restore matched 14 API responses, eight artifact hashes and all 25 forced-RLS tables, continued the saved SSE cursor and reproduced all four predictions with their saved model probabilities and explanations.

The first run caught a regression in `DatabaseLogin`'s redacted representation when connection target fields were added. Those fields now use the same redaction as the login fields, and the unit and native suites passed on rerun. Code review also found that an authorized workspace member could download a labeled archive outside the holdout inspection path. The final drill verified the restriction against the actual raw-file route.

The check records are `logs/verify-20261225T171339.354481Z.json` and `logs/s11-recovery-20261225T171048.425283Z.json`. The private recovery receipt contains the capture paths, source, split, artifact and dump hashes, and measurements. Owner visual review, trusted reference acquisition and a second database on the native service remain open.

### Holdout verification after restore

The rerun on PostgreSQL 17.12 passed all 12 stages and captured 13 screenshots in Chromium 159.0.8154.113. After worker termination, the replacement recovered four distinct predictions in 55.17 seconds from submission and rejected stale completion. Replay cancellation preserved one prediction. Fit cancellation followed a real completed fit step, published zero candidates and retained exposure records for all 15 development groups.

The schema and file restore rolled back an injected policy failure, then matched 15 saved API responses, eight artifact hashes and 25 forced-RLS tables. The restored rollback activation reproduced four predictions, including probabilities and explanations. The viewer still received a 404 for the labeled archive. The owner received the original inspection receipt after restart. The viewer, editor and owner request without CSRF each received a denial. A new sealed split with a different assignment hash received `HOLDOUT_ALREADY_EXPOSED` on a confirmatory request.

The private receipts are `logs/verify-20261225T173654.728650Z.json` and `logs/s11-recovery-20261225T173354.393318Z.json`. The screenshots cover the running generated-data workbench. Full MVP acceptance still requires trusted reference acquisition and source and member hash verification, mixed-source training evidence, owner visual review and a separate-database restore on the configured service.

### Session invalidation on restore

The full verification run on December 25 passed all 12 stages on native PostgreSQL 17.12, including 39 backend unit tests, 15 frontend tests and the generated-data Chromium walkthrough. The private receipts are `logs/verify-20261225T175949.878937Z.json` and `logs/s11-recovery-20261225T175645.656969Z.json`. The recovery receipt links 13 local screenshots and records the source, split, artifact and dump hashes.

After actual worker termination, the replacement recovered four unique replay predictions in 53.58 seconds from submission and rejected stale completion. Replay cancellation retained one committed prediction. Fit cancellation took 6.24 seconds from worker start after a completed fit step, retained 15 development-group exposures and published zero candidates.

The drill rolled back the injected policy failure and then restored all 25 forced-RLS tables and eight verified files. The restored API denied the copied sessions and pending sign-in challenge. After fresh sign-in it matched 15 saved responses, resumed the saved SSE cursor, replayed the authorized inspection receipt and rejected confirmatory evaluation of a reseeded holdout. The restored rollback activation reproduced all four prediction classes, probabilities and explanations.

The separate-database command exited 1 before fixture setup. Read-only probes confirmed that `sentinel_s11_restore` is absent on the configured service and that both existing roles lack `CREATEDB`.

## December 26 native verification

All 12 `verify` stages exited 0, including 41 backend tests, 15 frontend tests, the ordinary-role database authorization suite and the live Chromium workflows. The run used Windows AMD64 with eight logical CPUs, Python 3.12.10, Node.js 24.18.0, PostgreSQL 17.12 and Chromium 159.0.8154.113. A separate startup probe received HTTP 200 from the API on 8103 and from the readiness route through the Vite proxy on 5103. Chromium rendered the sign-in screen through Vite.

The recovery drill retained 13 synthetic screenshots. The replacement worker recovered four unique replay predictions in 47.67 seconds from submission and rejected stale completion. Replay cancellation preserved one committed prediction. Fit cancellation took 6.28 seconds from worker start after a real fit step, kept 15 development-group exposures and published zero candidates.

The schema restore rolled back the injected policy failure, then restored eight hash-verified artifacts and all 25 forced-RLS tables. After fresh sign-in, it matched 15 API responses and reproduced all four predicted classes, probabilities and explanations with the rollback activation. The earlier unavailable-cursor check used an ID that had never existed. This run also resumed the oldest in-window persisted cursor, then verified `resync_required` after one more event moved it outside the replay window. The restored holdout remained consumed and rejected confirmatory evaluation after reseeding.

The private receipts are `logs/verify-20261225T184105.227610Z.json`, `logs/s11-recovery-20261225T183809.289381Z.json` and `logs/s11-startup-20261225T184143.531227Z.json`. Receipt filenames use UTC. The dedicated restore target is still absent on `127.0.0.1:5433`, and both configured roles lack `CREATEDB`. The dedicated-database command again exited 1 at its read-only connection check. Full MVP acceptance still needs trusted reference acquisition and verification, mixed-source training evidence and owner visual review.

### Queued-work recovery

On December 26, all 12 `verify` stages exited 0 on PostgreSQL 17.12, including 41 backend tests and 15 frontend tests. Chromium 159.0.8154.113 completed the generated workflow and captured 14 screenshots. After termination, the replacement worker recovered four unique replay predictions in 47.91 seconds from submission and rejected stale completion. Replay cancellation preserved one prediction. Fit cancellation took 5.94 seconds from worker start, published zero candidates and retained 15 development-group exposures.

The schema restore first rolled back the injected policy failure, then restored eight hash-verified artifacts and all 25 forced-RLS tables. Fresh sign-in recovered 15 matching API reads and the pre-backup queued job. Retrying that job's submission returned the original receipt. The worker claimed it in one successful attempt, advanced the saved event stream and reproduced all four classes, probabilities and explanations from the pinned rollback activation. A mobile viewer opened the recovered batch in Chromium. The restored holdout still rejected confirmatory evaluation after reseeding.

The private receipts are `logs/verify-20261225T191008.502571Z.json` and `logs/s11-recovery-20261225T190739.009054Z.json`. They retain the source, split, model and dump hashes, runtime details, stage exits, fixture measurements and screenshot paths. The separate-database check exited 1 before fixture setup because `sentinel_s11_restore` was absent on the existing service. Full MVP and owner review remain open as described above.
