# Local inference and replay

The **Inference** workspace serves the active frozen pump-leakage model for an asset. Editors and owners preview compatibility, acknowledge physical scope when required, and choose batch inference or paced local replay. Viewers can inspect committed batches and prediction explanations. Use the job link to monitor progress or request cancellation as an editor or owner.

## Input and model scope

The compatibility report compares the approved hydraulic-cycle-v1 key and version, 60-second duration, required native sensor IDs, rates, units, counts, feature profile and extractor version. A model can ignore approved extra native channels. An unknown sensor or failed validation blocks submission altogether. The dataset must be attached to the selected active asset. Submission checks these conditions again and pins the current deployment rather than trusting a browser preview.

A structurally compatible user-declared rig remains external to the model's verified physical domain. The report and predictions carry that warning. A synthetic asset or dataset produces a simulation batch and a synthetic-only warning. Synthetic model training and exploratory evaluation are also identified. Verified reference scope requires trusted reference provenance for both input asset and dataset and single-reference-rig training provenance. The trusted UCI importer is pending. The original reference description and CC BY 4.0 attribution are in the [dataset notes](features-and-splits.md).

## Serving and explanations

The worker verifies the frozen model configuration and private JSON artifact hash. A time-bounded, supervised subprocess hashes and reads the original ZIP, runs the same deterministic native-cycle extractor used for development, and scores its ordered predictors. It returns only source keys, predictions and explanations. Serving never fits a transform or an estimator. Model probabilities are uncalibrated. Measuring accuracy requires accepted human labels.

| Model | Served output | Per-cycle explanation |
| --- | --- | --- |
| Standardized multinomial logistic regression | Softmax over the three class logits | Up to eight largest absolute coefficient contributions, with raw feature units, class intercept and the sum of remaining terms. These terms reconstruct the selected logit. |
| Small random forest | Average class proportions across trees | For up to eight sensor means in feature-profile order, change one mean 1% toward zero and measure the difference in the chosen class probability. This probe can combine physically implausible feature values and is unsuitable for causal diagnosis. |
| Majority-class dummy | One-hot probability for the development majority | A versioned explanation identifies the constant baseline and its lack of sensor terms. |

The worker resolves scored keys against validated cycle IDs. A batch persists one prediction per cycle, with its frozen model ID, predicted class and explanation method version. Migration 0005 adds deployment binding, ordered prediction identity and matching model/class constraints for served explanations. The prediction API also includes processing mode, simulation status and the pinned evaluation scope when a prediction is read on its own. Acknowledgement remains separate from accepted labels, and serving does not alter the S07 exposure ledger.

## Replay and recovery

Batch mode publishes all predictions together after scoring. Paced mode publishes one committed prediction at a time, in lexicographic source-key order. This deterministic order represents completed-cycle processing with no verified operating chronology. Replay is always a simulation. It uses a minimum publication interval from 100 to 5,000 ms and the configured time limit per worker attempt. The default interval is 200 ms. Publication timestamps describe the app's work. The run can take longer per cycle than the interval because scoring, storage and scheduling take time.

Each publication and the corresponding job progress and SSE event share a database transaction fenced by the current lease token and expiry. The final publication also commits the job's success in that transaction, so a later cancellation cannot relabel a fully published run. After lease loss, the next worker verifies and resumes after the committed prefix of cycles and honors the last publication time. Cancellation preserves already committed predictions and halts at the next worker checkpoint. Browser pause holds the displayed page while the job and its progress remain active. Refresh or reconnect fetches the persisted batch, current job and paginated predictions again.

Select **Open prediction review** from a result to see its recorded acknowledgement and cycle-level label history. [Review workflow](annotation-review.md)

## Verification commands

Build with `npm.cmd run build`, then run `python -m scripts.project inference-test --browser` for the browser and native database workflow. Run `python -m scripts.project inference-test` for the API and worker checks alone. The suite uses generated samples, ordinary runtime credentials and a disposable schema on the existing PostgreSQL service. Test captures and run receipts stay in ignored local storage.

The Windows run on PostgreSQL 17.12 and scikit-learn 1.8.0 used one worker CPU thread. Four generated cycles per model matched the predictions and probabilities of all three fitted estimators. The test reconstructed the logistic logits and independently checked the forest sensitivity probes. PostgreSQL rejected duplicate batch/cycle rows and mismatched explanations. Its transaction IDs confirmed that full batch publication and the last replay publication each committed with their own success event.

The interrupted four-cycle replay requested 1.2 seconds between publications and recorded gaps of 3.927, 1.222 and 1.206 seconds, including recovery. The API rejected an unknown sensor and required acknowledgement for a structurally compatible external input. A separately declared synthetic batch retained its simulation status. Chromium checked rejection, local replay labeling, display pause and resume, refresh, and viewer access at 390, 768, 1440 and 1920 pixels. These generated fixtures verify serving behavior. Official-data evaluation and human release review remain separate gates.
