# Monitoring reports

## Report workflow

Owners and editors can queue a comparison in **Measured monitoring** or **Simulation reports**. Choose an asset, one of its successfully completed batches and a frozen model for the reference. The displayed served model identifies the predictions that already exist. The reference model independently identifies the distribution used for comparison. Viewers can open report history, inspect features and follow links to the batch, models and job.

`POST /api/v1/tenants/{tenant_id}/monitoring-runs` accepts `batch_id`, `reference_model_id` and an optional simulation-only `perturbation`. The request requires CSRF and an idempotency key. A replay rechecks membership and role. The list route defaults to measured reports. Use `simulation=true` for simulation history. The job and report are durable, and the shared tenant event stream refreshes the page when the state changes.

## Measures and support

| Measure | Definition |
| --- | --- |
| Batch quality | Validation counts and quarantined fraction, saved predictions and their class counts, recorded app processing times, successful attempt runtime and attempts with an error code |
| Reference sample | Cycles in the selected frozen model's development partition, matched to the feature artifact and split assignment hashes |
| Feature comparison | Finite cycle count and missing fraction per cohort, shared histogram bins in the feature unit, and a descriptive two-sample KS distance when each cohort has at least 50 finite cycles |
| Accepted-label accuracy | Correct predictions divided by predictions with an accepted human label from measured inference, with class support, label sources, coverage and median time from annotation submission to acceptance |

The worker uses the frozen extractor and the validated original archive to reconstruct features for the batch prediction keys. The comparison checks hashes and schema compatibility. A schema mismatch preserves the batch quality and reference sample counts. It reports the reason and leaves the batch feature counts, histogram, and KS distance unavailable. Below the minimum sample count, compatible reports retain the counts and histogram and display an insufficient-samples state for KS. Histograms use up to ten equal-width bins across the finite values from both cohorts. Constant values share a single bin.

The label snapshot uses the latest explicitly accepted annotation per cycle whose request originated from measured inference. A later replay annotation cannot replace that measured acceptance. A later measured acceptance takes effect when a new report runs. Acknowledgement, pending and rejected annotations, source-archive labels and model probabilities do not enter measured accuracy. With zero accepted labels, the denominator is shown and accuracy is unavailable. The subset of reviewed cycles can be selective.

## Simulation and physical scope

Synthetic asset or dataset inference and paced local replay inherit the simulation flag. These reports have a separate history and omit accepted-label accuracy. For a compatible reference, the optional perturbation adds 1 bar to the extracted PS1 mean for each cycle. Other features, saved predictions and source archives stay outside that transformation. An incompatible reference displays the offset as unavailable. This is a feature-distribution sensitivity check.

The comparison reflects the selected samples. A large KS distance alone does not establish degradation or its cause. The UCI reference domain covers one experimental rig. App processing and review timestamps describe the workbench lifecycle. Holdout outcomes and labels play no part in the comparison, and the reporting job does not change exposure state.

## Verification

Build with `npm run build`, then run `python -m scripts.project monitoring-test --browser`. The suite builds its fixture cohorts on the configured PostgreSQL 17 service inside a disposable schema. It runs the same HTTP, worker and workbench entry points used for real reports with an ordinary runtime login. The harness uses generated archives and a dummy classifier and writes its receipt and screenshots to ignored `logs/`.

On December 12, 2026, `python -m scripts.project verify` exited 0. The monitoring test checked histogram counts and KS distance for 66 batch cycles against 54 development cycles. A four-cycle batch kept its histogram counts and showed insufficient support for KS. In the label fixture, two of four predictions had accepted measured labels and one matched. Replay annotations and simulation reports were excluded from measured results. Chromium exercised report submission, feature units, incompatible reference handling, refresh and viewer access at 390, 768, 1440 and 1920 px. These figures describe generated fixtures.
