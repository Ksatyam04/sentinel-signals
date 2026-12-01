# Roadmap and resumption

The coordinator's TASKS.json is authoritative. Proposed commands become executable in S00; commands/evidence remain empty in the initial ledger because none has been implemented or run.

| Milestone | Tasks and stage | Observable result |
|---|---|---|
| M0 Foundation | S00–S03, stage 0 | Windows setup, real command failures for missing prerequisites, schema/auth, deterministic parser fixtures and UI state components |
| M1 Vertical slice | S04, stage 1 | Browser upload persists an asset/dataset, worker validates and UI receives real progress |
| M2 Experiments | S05 stage 1; S06 stage 2 | Versioned features and cycle splits; bounded development training produces actual model candidates |
| M3 Registry and inference | S07–S08, stage 2 | Immutable versions, promotion/rollback, compatibility checks and persisted batch/replay predictions |
| M4 Review and monitoring | S09–S10, stage 2 | Human acknowledgement/label trail and actual batch monitoring separated from simulation |
| M5 Release and extension | S11 stage 2; S12 stage 3 | Complete dynamic MVP verified after restart; then justified robustness/optimization extensions |

## Blocker strategy

Database unavailable: S02 parser/fixture work and S03 component states remain useful. Official dataset unavailable: develop against clearly labeled synthetic signals, retain the source blocker and avoid training claims. Long model run fails: preserve logs/configuration, reduce a declared development budget and finish independent review/UI/validation work. A hard scientific limitation is documented, not “fixed” by invented labels or partitions.

One active writer claims a ready task. Shared schema/auth fixes belong to the coordinator. Record exact commands, exit status, result paths and unresolved limitations. Retry an unchanged failure at most twice before marking it blocked. Resume with a brief status scan and the next dependency-ready task instead of rediscovering the project. Model jobs have their own small candidate/time budgets.

## Scope and time

December's reference-build target is a complete working product with disclosed AI authorship. Personal implementation practice and deeper mathematical study continue in later months and do not halt reference work. Local execution must remain useful after a temporary subscription expires. The amount of generated code is not evidence of independent mastery; the assessment in LEARNING.md is separate. Finish the core workflows before adding another target, neural network, cloud service or elaborate visual theme.
## Required post-MVP anomaly coverage

S13 depends on S11 and implements the detector lifecycle defined in ADVANCED_METHODS.md, ADVANCED_API.yaml and advanced_schema.sql. It is required for the portfolio's anomaly-detection claim, with actual eligible reference support and measured results. S12's other advanced work is not a prerequisite. The core product remains useful while an ineligible anomaly protocol is correctly reported and repaired with justified data/scope.
