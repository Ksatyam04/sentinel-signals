# Development experiments

S06 evaluates pump leakage classes 0, 1 and 2 on sealed, cycle-level splits through the local API and worker. The validation workbench supplies the labeled dataset. The experiment endpoints require tenant membership. Owners and editors can submit and cancel jobs with a session, CSRF token and Idempotency-Key. Viewers can read the development reports and candidate metadata.

## Run the workflow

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

Candidate bundles contain JSON numeric state, including dummy class priors, fitted scaler and logistic parameters, or fitted forest topology and leaf class values. They carry the source, feature and split hashes and configuration. The worker closes, hashes and finalizes files under ignored local storage before committing file pointers, candidate rows, measures and completion in a lease-guarded transaction. A failed transaction can leave an unreferenced file. Assignment and model bundles stay private. Release evaluation, freezing, promotion and human label approval remain separate product gates. [Evaluation and exposure rules](../ML_EVALUATION.md)

## Model and dataset cards

The three candidate families are majority-class dummy, standardized multinomial logistic regression and a shallow random forest. Standardization is learned separately within each logistic training fold. All stored candidates are refit on the full development subset. Metrics come from predictions made on each fold's validation subset and aggregated across development. Macro F1 and balanced accuracy average the classes present in the validation subset. A missing class has unavailable recall and receives an explicit warning. The artifacts are unfrozen candidates for the declared extractor and native channels.

The integration fixture contains 18 deterministically generated 60-second matrix cycles with five native channels. It uses assigned synthetic labels and label-dependent signal offsets with overlapping variation. The run uses 15 development cycles across three folds and seals three final cycles. Results describe this fixture and have no field, fleet, accuracy or remaining-useful-life implications. Model rows derive `synthetic_only` from validated source provenance. User-declared inputs receive `user_declared_unvalidated`. Any future verified UCI import must provide source and member-hash evidence for the single-rig scope. [UCI Hydraulic Systems dataset and CC BY 4.0 attribution](https://archive.ics.uci.edu/dataset/447/condition+monitoring+of+hydraulic+systems)

The serving check fits these three families on the synthetic development fixture and scores a separate four-cycle generated archive without outcome labels. The test declares that input as user-provided to exercise the external-domain warning and checks prediction and explanation parity against the fitted estimators. Served probabilities do not provide accuracy evidence; release evaluation and accepted human labels retain their own gates. [Inference fixture and explanation methods](local-inference.md)

## Native verification

On Windows with Python 3.12.10, scikit-learn 1.8.0 and PostgreSQL 17.12, a 90-second, two-thread run completed 12 fits. The supervised stage took 5.33 seconds and the fitting process peaked at 131.58 MiB. The earlier 30-second trial reached the enforced deadline on this host.

| Candidate | Out-of-fold macro F1 | Out-of-fold balanced accuracy |
| --- | ---: | ---: |
| Majority-class dummy | 0.167 | 0.333 |
| Standardized logistic regression | 0.330 | 0.333 |
| Random forest, 24 trees, depth 4 | 0.389 | 0.467 |

Each aggregate includes five development cycles per class. The verification checked the fitted scaler against the development-only mean, compared artifact hashes against PostgreSQL, reopened the report after an API restart, and verified that the three holdout cycles had no exposure records or release evaluation.
