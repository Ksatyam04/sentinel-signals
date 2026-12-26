# Development experiments

S06 evaluates pump leakage classes 0, 1 and 2 on sealed, cycle-level splits through the local API and worker. The validation workbench supplies the labeled dataset. The experiment endpoints require tenant membership. Owners and editors can submit and cancel jobs with a session, CSRF token and Idempotency-Key. Viewers can read the development reports and candidate metadata.

## Run the workflow

In the built workbench, **Experiments** lists validated datasets and their saved cycle splits. Extract features, wait for the worker, seal a split and run the bounded candidate comparison. The results show persisted out-of-fold metrics, class support and measured fitting resources. Choosing a candidate opens its registry version. Owners and editors can submit runs. Viewers can reopen saved results.

`python -m scripts.project experiment-test` exercises the normal HTTP routes and the real worker on PostgreSQL 17. It generates a labeled fixture, uses the configured ordinary runtime login for requests and jobs, and cleans up its disposable schema and private artifact directory. Each aggregate receipt is written to a timestamped file under ignored `logs/s06-development-*.json`.

To run with a validated dataset, use the following endpoints under `/api/v1/tenants/{tenant_id}`. The worker must be running for queued stages to finish. [OpenAPI contract](../API.yaml)

1. Submit `POST /datasets/{dataset_id}/features` with `{"extractor_version":"hydraulic-features-v1","profile":"low_memory_v1"}`. Poll `GET /jobs/{job_id}` from the returned receipt, or refresh from tenant `job.updated` events. Read the result metadata at `GET /feature-sets/{feature_set_id}`.
2. Submit `POST /split-protocols` with the dataset ID, `method: cycle_stratified`, an integer seed, `holdout_fraction: 0.2` and `cv_folds: 3`. This binds the most recently completed feature set for the dataset and returns its ID, the split ID and the assignment digest. This split needs at least four distinct native-cycle groups in each class. Matrix row-order sensitivity is also available where all training subsets contain the three classes.
3. Submit `POST /experiments` using the feature set and split IDs from the previous response. The server limits the search to five distinct configurations, two CPU threads and the smaller of the declared deadline and current workspace limit. The deadline includes subprocess startup. The worker enforces it by stopping the child. The random forest uses one fitting job to keep parallelism within the CPU budget.
4. After the job succeeds, read `GET /experiments/{experiment_id}` and `GET /models/{model_id}`. The experiment contains aggregate out-of-fold scores, each fold's class support and metrics, misclassified development cycles, refit timing, peak fitting-process memory and measured single-cycle prediction latency. The latter samples up to 20 validation cycles per fold. The candidate metadata includes its artifact hash and physical-domain scope. The job cancellation endpoint also accepts feature and experiment job IDs.

```json
{
  "feature_set_id": "<feature set UUID returned by the split>",
  "split_protocol_id": "<split UUID>",
  "candidates": [
    {"algorithm": "dummy"},
    {"algorithm": "logistic_regression", "regularization_c": 1.0},
    {"algorithm": "random_forest", "n_estimators": 24, "max_depth": 4}
  ],
  "resource_budget": {"cpu_threads": 2, "max_seconds": 90, "max_candidates": 3}
}
```

## Artifact and holdout handling

The feature job reuses the archive validator and checks the stored original digest. The Parquet artifact stores native-unit predictor values with cycle keys and canonical group hashes as separate columns from the predictors. Source labels stay in the validated cycle metadata. A split stores canonical assignments and their digest and starts in the sealed state.

Before training, the parent checks the Parquet and split digests, reconstructs the canonical assignments and projects only development rows into the fitter's private scratch directory. The split auditor uses the validated source labels for stratification and class checks. The fitter receives development cycle IDs, fold indices, approved predictor columns and targets. Cycle IDs and indices identify fold membership and mistakes. The estimator matrix contains only the approved predictors. The parent records development exposure for canonical native groups before starting the child. All current hydraulic imports use the same anchor-hash source family, which preserves the exposure identity across aliases, repackaging and provenance changes. The registry uses the same lock namespace and acquisition order for inspection and final reservations. Failed or interrupted fits can leave conservative development exposure records. [Frozen model registry](model-registry.md)

Candidate bundles contain JSON numeric state, including dummy class priors, fitted scaler and logistic parameters, or fitted forest topology and leaf class values. They carry the source, feature and split hashes and configuration. The worker closes, hashes and finalizes files under ignored local storage before committing file pointers, candidate rows, measures and completion in a lease-guarded transaction. A failed transaction can leave an unreferenced file. Feature files, assignment manifests and fitted model bundles stay in local artifact storage. The workbench reads their metadata and computed results through the tenant API. Release evaluation, freezing, promotion and human label approval remain separate product gates. [Evaluation and exposure rules](../ML_EVALUATION.md)

## Model and dataset cards

### Dataset card

The training fixture contains 18 generated 60-second matrix cycles with five native channels. Its generator assigns six cycles to each pump-leakage class and adds label-dependent signal offsets with overlapping variation. The split uses 15 development cycles across three folds and reserves three final cycles. The four-cycle serving fixture uses the independent exchange format and has no archive outcome labels. The release walkthrough declares that generated serving fixture as user-provided to check the external-domain warning. Its accepted annotation comes from a separate generated inspection record.

The generators supply original invented values, using the published UCI hydraulic schema. The UCI source describes one experimental rig. Verified acquisition needs the source and member hashes before the application can assign that provenance. [Fixture generators](../data/fixtures/synthetic_archives.py) · [UCI Hydraulic Systems dataset and CC BY 4.0 attribution](https://archive.ics.uci.edu/dataset/447/condition+monitoring+of+hydraulic+systems)

### Model card

The three candidate families are majority-class dummy, standardized multinomial logistic regression and a shallow random forest. They classify pump leakage classes 0, 1 and 2 from completed hydraulic cycles with the recorded native channels. Standardization is learned inside each logistic training fold. Stored candidates are refit on the full development subset. Macro F1 and balanced accuracy average the classes present in the fold validation results. A missing class has unavailable recall and receives an explicit warning.

The browser drill freezes the dummy and logistic candidates and records their exploratory evaluations and deployment history. The inference integration checks predictions and explanations against the fitted estimators. Model scope is `synthetic_only` for the training fixture. The results describe the generated cycles. The workflow provides no field accuracy, fleet generalization, advance warning or remaining-useful-life estimate. The receipt records source, split, feature and frozen artifact hashes alongside class support and resource usage. [Inference fixture and methods](local-inference.md) · [Native drill](native-recovery.md)

The 15 December 2026 walkthrough reproduced out-of-fold macro F1 of 0.167, 0.330 and 0.389 for the dummy, logistic regression and forest, respectively, on five development cycles per class. Its two-thread job recorded 12 fits, 5.48 seconds of supervised wall time and 131.65 MiB peak fitting-process memory on the eight-logical-CPU Windows host. After PostgreSQL and artifact restore, the rollback activation reproduced the class, probabilities and explanation for all four inference cycles. [Recovery evidence](native-recovery.md#verification-history)

The later standalone recovery drill reproduced the three scores and the same class support. Its 12 fits used 12.59 seconds of supervised wall time and peaked at 123.74 MiB in the fitting process. Both frozen versions retained exploratory evaluations. A separately cancelled fit retained exposure to the 15 development groups and published zero candidates. [Recovery receipt details](native-recovery.md#verification-history)

The December 25 native drill again measured macro F1 of 0.167, 0.330 and 0.389 and balanced accuracy of 0.333, 0.333 and 0.467 on the generated development folds, with five cycles per class. The 12 fits used 11.47 seconds of supervised wall time and peaked at 131.30 MiB. The restored rollback activation reproduced all four served class predictions, probabilities and explanations. Both frozen evaluations retained exploratory scope. [Private receipt and native recovery results](native-recovery.md#december-25-native-acceptance)

The holdout recovery rerun reproduced those scores on the same generated workload. Its 12 fits took 12.33 seconds of supervised wall time and peaked at 131.91 MiB. The restored release kept the generated holdout consumed and rejected confirmatory scoring on a reseeded split because the native cycles already had exposure records. [Holdout verification after restore](native-recovery.md#holdout-verification-after-restore)

The session-invalidation rerun reproduced the three out-of-fold scores with five development cycles per class. Its two-thread job completed 12 fits in 11.78 seconds of supervised wall time and peaked at 131.07 MiB. After fresh sign-in, the restored rollback activation reproduced all four predictions and explanations, and the reseeded split remained ineligible for confirmatory scoring. [Native restore evidence](native-recovery.md#session-invalidation-on-restore)

The December 26 native run used the same generated dataset design with five development cycles per class and three held-out cycles. Observed macro F1 was 0.167, 0.330 and 0.389 for the dummy, logistic regression and random forest respectively. Balanced accuracy was 0.333, 0.333 and 0.467. The two-thread job completed 12 fits in 11.63 seconds of supervised wall time and reached 125.25 MiB peak fitting-process working set. Both frozen evaluations were exploratory. Restored serving reproduced four predictions with their probabilities and explanations. [Native receipts and runtime](native-recovery.md#december-26-native-verification)

The queued-work recovery run reproduced those development scores with the same dataset design. Its two-thread job completed 12 fits in 4.70 seconds of supervised wall time and peaked at 131.61 MiB in the fitting process. The restored worker completed the pre-backup inference submission with the frozen rollback model and reproduced all four predictions and their explanations. The receipt identifies the generated training and serving archives by SHA-256 and records the frozen model and split hashes. [Queued-work recovery evidence](native-recovery.md#queued-work-recovery)

The interrupted-replay recovery run used the same generated fixtures and five development cycles per class. It reproduced the reported macro F1 and balanced accuracy for all three candidates. The two-thread job completed 12 fits in 11.81 seconds of supervised wall time and reached 125.96 MiB peak fitting-process memory. Both frozen evaluations remained exploratory. Restored replay and batch serving reproduced four baseline predictions, including model probabilities and explanations. The private receipt records the configuration, source and split digests, frozen model digests and host measurements. [Interrupted replay verification](native-recovery.md#interrupted-replay-across-backup-and-restore)

The holdout-manifest recovery run reproduced the three development scores on the generated 18-cycle training fixture. It completed 12 fits in 11.28 seconds of supervised wall time and reached 131.29 MiB peak fitting-process memory. Both releases retained their exploratory evaluations. Restored inference matched all four baseline predictions, probabilities and explanations. The application kept assignment manifests private and preserved the existing audited inspection and one-time evaluation controls. [Holdout-manifest recovery evidence](native-recovery.md#private-holdout-manifests-across-recovery)

The December 26 training-artifact regression run measured macro F1 of 0.167 for the dummy, 0.330 for logistic regression and 0.389 for the forest with five development cycles per class. The two-thread fixture job recorded 12 fits, 0.84 seconds of supervised wall time and 131.40 MiB peak fitting-process memory. Restored inference matched four baseline predictions with probabilities and explanations. Metadata remained readable through the tenant API, and the feature file and fitted bundles stayed in private storage. [Training-artifact recovery evidence](native-recovery.md#private-training-artifact-regression)

## Native verification

On Windows with Python 3.12.10, scikit-learn 1.8.0 and PostgreSQL 17.12, a 90-second, two-thread run completed 12 fits. The supervised stage took 5.33 seconds and the fitting process peaked at 131.58 MiB. The earlier 30-second trial reached the enforced deadline on this host.

| Candidate | Out-of-fold macro F1 | Out-of-fold balanced accuracy |
| --- | ---: | ---: |
| Majority-class dummy | 0.167 | 0.333 |
| Standardized logistic regression | 0.330 | 0.333 |
| Random forest, 24 trees, depth 4 | 0.389 | 0.467 |

Each aggregate includes five development cycles per class. The verification checked the fitted scaler against the development-only mean, compared artifact hashes against PostgreSQL, reopened the report after an API restart, and verified that the three holdout cycles had no exposure records or release evaluation.

### Error analysis on the generated development cycles

`logs/s06-development-20261212T114929.016357Z.json` retains the confusion matrices, candidate settings, artifact hashes and host measurements for the 15 out-of-fold predictions.

- The majority-class dummy predicted class 0 for all 15 cycles. It found all five class 0 cycles and missed all ten weak or severe leakage cycles.
- Logistic regression missed all five weak leakage cycles, assigning two to class 0 and three to class 2. It also downgraded two of five severe cycles to weak. Balanced accuracy matched the dummy at 0.333 despite higher macro F1.
- The 24-tree forest found four of five severe cycles and three of five no-leakage cycles. It still missed every weak cycle, assigning three to no leakage and two to severe. Its higher aggregate score did not resolve the weak-class error.

Measured p95 latency for a single fold prediction was 0.064 ms for the dummy, 0.343 ms for logistic regression and 1.306 ms for the forest on this Windows host with eight logical CPUs and 7.75 GiB of physical memory. The 12 fits used a two-thread budget, 131.55 MiB peak fitting-process memory and 2.72 seconds of supervised stage time. The per-cycle latency measures model prediction. API, archive parsing, feature extraction and worker startup have separate costs.
