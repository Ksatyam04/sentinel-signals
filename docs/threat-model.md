# Local workbench threat model

The native workbench trusts the Windows operator, PostgreSQL service, migration owner and worker process. Browser sessions, workspace memberships, upload contents and client-supplied record IDs cross trust boundaries. The ordinary runtime login has forced row-level security on tenant tables. The migration owner and files on disk remain privileged assets. Loopback-only deployment limits network reach. Host users who can read the local database, local artifacts or backups may see information unavailable through the API.

| Risk | Control and verification |
| --- | --- |
| Cross-workspace record access | The API checks the session and tenant membership in the same transaction as each data read. Tenant filters and PostgreSQL RLS both apply. `db-test` verifies two synthetic tenants with ordinary runtime credentials. The browser and HTTP suites probe records and event cursors across workspaces. |
| Unauthorized or repeated mutation | CSRF protects authenticated mutations. Keyed submissions recheck role and tenant before replay. The HTTP suites cover missing CSRF, viewer submission failures, editor promotion failures and concurrent owner requests. |
| Malformed or oversized local uploads | Archive validation checks path and expansion limits, channel declarations and sample counts. The worker quarantines invalid inputs and retains findings. `validation-test` exercises generated malformed and incompatible ZIPs. |
| Corrupt files or publication after lease loss | Workers and cycle inspection verify the source digest. Fitted bundles use numeric JSON state. Only a worker with the current lease can publish. `recovery-test` terminates a worker after its first committed replay prediction and checks prefix preservation, replacement and cancellation. |
| Holdout exposure or incorrect provenance | Client uploads cannot grant official-reference status. Cycle reads omit source labels, and raw archive download requires an exchange archive with explicitly unlabeled validated cycles. The owner-only inspection operation records exposure, and the registry reserves canonical groups under a lock. `registry-test` checks aliases, repackaging, reseeding and one-time final reservations with generated fixtures. |
| Export exposure and spreadsheet formulas | The inference CSV checks membership and batch ownership, uses private attachment headers, includes only accepted operational labels, and neutralizes formula-leading text. The normal JSON prediction read preserves exact cycle identifiers. |
| Data exposure through recovery media | The drill copies only referenced artifacts into an isolated directory, checks their hashes, restores forced RLS and verifies access before serving from the restored copy. Screenshots and receipts stay in ignored local storage. |
| Reactivation of a signed-out session after backup | The restore transaction revokes every copied active session and clears pending sign-in challenges before the API opens. Users sign in again to recover authorized receipts and event cursors. |

## Open verification boundaries

The official UCI importer and verified source/member manifest remain pending. Backups and restored files require the same local access controls as the original data. The default native fixture drill restores a disposable schema on the existing service. Repeating a separate-database restore on that service requires a preprovisioned empty target. Nonlocal deployment needs its own verification.
