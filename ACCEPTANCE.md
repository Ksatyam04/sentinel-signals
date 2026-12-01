# Completion and verification

## Dynamic MVP: every item is required

1. A clean documented Windows setup starts PostgreSQL-backed API, React UI and worker on the assigned ports. Migration, seed, smoke, test, verify, worker and serve commands exist and actually execute. Seeded demonstration identities/data are explicit; secrets remain in ignored local configuration.
2. Owner/editor/viewer permissions work. Two tenants cannot access each other's assets, files, jobs, SSE events, cycles, models, labels or exports through list/detail/action paths. Missing/invalid CSRF fails on mutations. Viewer submissions and editor promotion fail.
3. A browser creates an asset and uploads a small compatible archive. The server stores its hash, validates asynchronously and persists cycle findings. Wrong rate, wrong unit, missing channel, traversal archive and expansion-limit cases fail safely with useful errors.
4. Job progress survives refresh. SSE reconnect with a valid cursor resumes; an expired cursor triggers resynchronization. Polling works if streaming is unavailable. Killing/restarting a worker recovers an expired lease without duplicate prediction effects. Cooperative cancellation and stale-worker completion are tested.
5. Features preserve units and reproduce known-signal fixtures. The split audit proves cycle disjointness and rejects leaked label columns. Development-only dummy/logistic/tree experiments create actual metrics and model artifacts. A frozen holdout is not used for tuning.
6. Freeze captures model/artifact/configuration hashes. Owner promotion atomically changes one active deployment. Two concurrent promotions cannot leave two active versions. Rollback creates an auditable activation of a prior asset release. Exploratory evaluation remains visibly labeled.
7. A compatible batch produces persisted predictions. Incompatible unknown sensors never receive normal predictions. New-rig but schema-compatible input displays an external-domain warning. Paced replay is labeled as local processing/display of completed cycles; no invented live hardware feed or calendar chronology appears.
8. Prediction detail displays matching model explanations, acknowledgement and label request. Acknowledgement does not populate a true label. Annotation submission and acceptance are distinct actions with source/actor/time. Accepted-label metrics identify support and limitations.
9. Monitoring reports actual batch quality and reference comparisons. Too few cycles or absent labels shows unavailable metrics, not zeros. Synthetic noise/drift is isolated from measured totals. Charts distinguish app event times from within-cycle seconds.
10. The end-to-end walkthrough includes upload, actual validation, one bounded experiment, promotion, inference, review, monitoring, rollback and restart. Screenshots/video come from that running system. No stub response, decorative button or unexecuted example counts as completion.
11. Repacking/reimporting the same cycles, changing row aliases or reseeding a split cannot reset development/inspection/final exposure. Mixed exposed sets are rejected for confirmatory claims and remain explicitly exploratory. A genuinely fresh frozen bundle may include predeclared baselines; concurrent final requests and retry-after-failure cannot reserve a group twice. Record external-exposure declarations without claiming they are technically verified.
12. A client cannot submit verified-reference provenance. Spoofed names/manifests never obtain `reference_uci447`; trusted reference hashes are checked. User/synthetic/mixed training yields its actual scope, never the old unconditional reference-rig default. Crashes between file finalization and metadata commit leave a recoverable orphan, not a ready missing artifact.

## Advanced acceptance

S12 adds at least one justified feature/sensor ablation, a limited resource benchmark, a failure analysis and a deliberately labeled robustness simulation. A second target or neural model requires a separate experiment plan and valid labels. Later confirmatory claims need new untouched data; previously consumed test results cannot become fresh evidence. Native setup, backup/restore and artifact-retention behavior must remain tested.

## Evidence to retain

Keep command/exit-status records, test reports, screenshots, source and split hashes, configuration/model versions and hardware details. Record observed throughput/latency and workload size rather than promising a universal target. A development fixture demonstration and an official-data evaluation are separate evidence categories. Publish a model card, dataset card, threat model, two real architecture decisions and at least one actual bug/regression report when such a bug occurs. Do not manufacture a bug story to meet a quota.

The repository may be a complete AI-authored reference product while personal mastery is still incomplete. Report those statuses independently.
