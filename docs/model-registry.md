# Frozen model registry

The registry serves fitted versions of the pump leakage 0/1/2 classifiers. It records three distinct facts about each release: the training source boundary, the evaluation scope and the active asset assignment. Asset assignment uses the approved sensor profile. Physical validity for new equipment requires separate evidence.

## Workbench

1. Open **Models** and choose a fitted candidate. Owners and editors can freeze it. The server checks its artifact and stores the hash of its estimator configuration, predictor contract and training lineage.
2. An owner chooses a split, declares any external viewing of outcomes and chooses up to three compatible frozen baselines. The owner supplies a rationale for exploratory evaluation. The worker scores the selected model and each baseline on the same partition.
3. Review class support, the confusion matrix, measured runtime and any scope warning. Select a compatible asset and enter a promotion reason. An owner can restore an earlier retired activation from the asset history. The restored version carries its original evaluation and scope warning.

Viewer access is read-only. Ordinary dataset cycle reads omit source labels. Assignment manifests contain final-cycle identities and class counts and stay private to local processing. Owners can request an audited label inspection by giving a reason and idempotency key. Inspection records exposure before returning labels. [Tenant API](../API.yaml)

## Evaluation policy

An evaluation bundle records the scoring protocol and measures, the selected model and predeclared baseline hashes, source and feature hashes, split assignment checksum, canonical holdout groups, and the owner's external exposure declaration. A single transaction reserves every confirmatory group and creates its evaluation and job. Prior development, inspection or final exposure blocks a fresh confirmatory request, including when a ZIP is repacked or a split is reseeded. Confirmatory scope requires verified reference provenance for the evaluation source and models, distinct held-out groups, support for all three classes and no declared external exposure. The ledger cannot detect outcome viewing outside the application.

The worker verifies the pinned lineage and artifact hashes and scores only the held-out projection in a bounded local subprocess. JSON model state contains numerical parameters and tree data. The scorer uses the fitted state directly. PostgreSQL commits actual scores and baseline comparisons under the active lease. Scoring reports p95 single-cycle latency from up to 20 cycles per model and the scoring process's peak working set. Those measurements depend on workload and hardware.

Technical retries keep the same evaluation, job, attempt budget, bundle hash and reservations. Inspection and exploratory scoring of overlapping groups wait while the reserved evaluation can run, including after a retryable failure. Exploratory submission records inspection exposure and consumes the split. A successful confirmatory run records `evaluated`, and subsequent inspection can advance it to `consumed`. Both states bar fresh confirmatory use of the split. Group reservations persist across both stages and after a final failure.

## Deployment transactions

The service authorizes the owner and verifies CSRF before resolving an idempotent replay. It validates an available frozen model, its completed evaluation and the asset profile. Within the tenant event transaction it retires the current assignment and inserts a new one with the reason, actor, predecessor, audit entry and event. The PostgreSQL partial unique index fences the active row per tenant and asset. Rollback records both the superseded current assignment and the historical assignment being restored. Migration 0004 protects frozen lineage, published results and deployment history. Older rows keep their history, and releases without an S07 bundle cannot satisfy the release-ready check.

## Synthetic verification

Run `python -m scripts.project registry-test` for the native PostgreSQL integration, or build and add `--browser` for the owner and viewer journeys. The test fits the three approved model families on generated hydraulic cycles. It exercises the trusted-provenance decision branch with a synthetic fixture set up in a disposable schema by the migration role. Normal uploads cannot assign that status. HTTP and worker checks use the ordinary runtime login. This run establishes application behavior for the fixture. Official-data quality, generalization to other rigs and production serving have separate evidence requirements. The public data source and license are recorded in the [evaluation protocol](../ML_EVALUATION.md).

Successful runs save an ignored `logs/s07-registry-*.json` receipt with aggregate fixture results, model and source checksums, measured hardware and scoring resources, and deployment and reservation counts. The browser check saves desktop and mobile captures from the running fixture workspace in the ignored `logs/` directory.

The native PostgreSQL 17.12 integration observed one active row after two distinct owners promoted concurrently. Rollback left three activations and restored the historical model and evaluation. The holdout ledger retained three canonical reservations under one job through failure, retry and API restart. Repacking, reversing the source row order and reseeding the split still produced `HOLDOUT_ALREADY_EXPOSED`. Separate disposable checks exercised the migration from 0003 to 0004 against existing registry rows and matched fitted scikit-learn predictions against the exported scorer for all three families on generated probes.
