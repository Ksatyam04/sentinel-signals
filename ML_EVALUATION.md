# Scientific and model-governance contract

## Data meaning

The UCI hydraulic dataset provides 2,205 60-second cycles from one laboratory rig, not fleet deployment records. Pressure/power channels use 100 Hz, flow 10 Hz and the listed vibration/temperature channels 1 Hz. Preserve the official source and CC BY 4.0 attribution. The MVP target is pump leakage 0/1/2; other component labels and stability flag are evaluation metadata, not predictors. The 1 Hz vibration channel cannot support high-frequency bearing diagnosis. No RUL labels, calendar chronology, machine IDs or experimental run IDs may be invented.

Source: https://archive.ics.uci.edu/dataset/447/condition+monitoring+of+hydraulic+systems

## Features, splits and baselines

Freeze a cycle-level holdout before model fitting. Deterministic within-cycle feature extraction may precede splitting; anything learned across cycles—imputation values, standardization, feature selection, calibration—belongs inside training folds. If windows are introduced, assign cycles first and keep every window from one cycle in its partition. A disjoint split prevents direct window leakage; it does not establish independent neighboring cycles or new-machine validity.

Start with mean, standard deviation, RMS, range, quantiles, slope and a few physically explained spectral features. Track channel units and native sample rates. Compare majority-class dummy, standardized multinomial logistic regression and a small random forest on development folds. Limit the first search to five declared configurations and two CPU threads; record actual budgets and resource use. Advanced models require an error-based hypothesis. Compare raw channels with/without virtual efficiency channels if those channels are used.

Record split assignments, seed, source hash, feature version and class support. Contiguous cycle-index splits may be reported as sensitivity analyses, not verified temporal tests. Use metadata-derived grouping only when the metadata genuinely supports it. Do not fix missing-class folds by secretly moving final-test examples into development.

S05 implements the offline `hydraulic-features-v1` extractor and a versioned split manifest. Split construction and auditing require the predictor batch and label metadata to share a ZIP digest and archive format. The audit checks the ordered native predictor allowlist, canonical groups, full cycle coverage, class support and any supplied window assignments. Loading canonical manifest bytes reproduces the recorded split, including limitations such as missing class support in the cycle-index sensitivity split. Each canonical group uses exact float64 samples from the five mandatory native channels so a changed row alias, label, ZIP, split seed or feature profile preserves its identity. [Feature formulas and split manifest](docs/features-and-splits.md)

Leakage reference: https://scikit-learn.org/stable/common_pitfalls.html

S06 uses the existing tenant API and leased worker to run the first search. The split auditor can read validated source labels to stratify and verify the partition. The fitting child receives only development predictors, targets and fold IDs. Each logistic fit learns its scaler from that fold's training subset. Candidate artifacts are full-development refits linked to separately measured out-of-fold metrics. The job records distinct canonical development groups before starting the child and rejects development groups with a final reservation. It creates no release evaluation and leaves the split's holdout state sealed. [Development experiment workflow and evidence](docs/development-experiments.md)

## Release evaluation and consumed holdouts

Candidate comparison, mistakes, feature ablations and threshold choices use development data. Freeze the chosen model/artifact/feature configuration, then run one final release evaluation under the stored protocol. The API must prevent duplicate confirmatory evaluation records for the same protocol and frozen release. A retry after a technical interruption resumes the same evaluation, not a new tuning opportunity.

After final results influence a change, that holdout is consumed for new confirmatory claims. Later work can use genuinely new held-out data or remain explicitly exploratory. The dynamic product may still train, compare and promote a demonstration model with an `exploratory` evaluation badge and recorded rationale. This keeps development useful without falsely converting repeat testing into independent validation. A rollback points to an immutable previous model and its original evaluation record.

## Stable exposure and evaluation bundles

Use `sentinel_evaluation_exposures` for development, outcome inspection and final reservations, keyed by tenant, verified source family and canonical native-cycle group hash. Preserve the reference acquisition/member manifest and original cycle identity; record canonical sample fingerprints and reviewed aliases so repacking, row reordering, copied datasets, new split seeds or regenerated UUIDs cannot reset exposure. Windows inherit their parent cycle group. A changed label, feature extractor or model is not a new observation. For user sources without trustworthy identity, record the uncertainty and use exploratory evaluation until lineage and fresh groups are established.

All exposure writes take the same sorted transaction-scoped advisory locks on stable group keys. A final request checks previous development/inspection/final records across every dataset and split, then atomically reserves all groups with the frozen evaluation job. The unique final-group index fences concurrent reservations. A failed technical attempt resumes the same job and bundle hash; its reservations are retained. An inspection endpoint records access to outcome labels/errors before returning them. Changing a seed after the old development or final groups were inspected cannot create a new confirmatory test.

S07 keeps overlapping outcomes sealed against inspection and exploratory scoring while a confirmatory job is queued, running or failed with attempts remaining. The owner can resume that same bundle after a recoverable failure. Inspection after scoring or a terminal failure records exposure before returning source labels. The initial reservation remains permanent. The deployment registry preserves the evaluation scope and warning on every activation, including rollback. [Registry implementation](docs/model-registry.md)

Freeze one bundle containing the selected model, any predeclared baseline model IDs, feature/split/source hashes, metric definitions and reporting plan. Prespecified baseline and selected-model results may share this one evaluation; store their outputs under the bundle and do not choose a new winner after unsealing. If even part of the proposed set is exposed, reject confirmatory submission and permit an explicitly exploratory run, or require a genuinely fresh frozen subset with disclosed exclusions. A user cannot fix exposure by changing a protocol name.

Record known or uncertain external label/outcome exposure honestly. The application cannot detect viewing outside it, prove that cycles are independent, or certify that an analyst has forgotten earlier results. Public UCI labels are not secret. These controls support an auditable locked protocol, not a security guarantee or hard promise of statistical purity. Exposure identities stay within their tenant.

Only a trusted reference importer with verified source/member hashes may assign `reference_uci447`. A matching filename or client provenance value is insufficient. Derive model scope from actual training provenance: `single_reference_rig`, `user_declared_unvalidated`, `synthetic_only` or `mixed_unvalidated`; a verified source still does not establish fleet validity or successful model evaluation.

## Metrics and explanation

Report macro-F1, balanced accuracy, per-class recall, confusion matrix and support counts; include CPU inference latency and peak memory on stated hardware. Conditional cycle bootstrap intervals require an explicit exchangeability assumption. Otherwise publish fold variability and split sensitivity without an inferential deployment interval. Do not treat overlapping windows as independent observations.

For logistic regression, show standardized feature contributions to class scores and the relevant feature values; score contributions are not causal diagnoses. For tree models, use bounded perturbation sensitivity or a separately validated explanation library. Correlated features can make attribution unstable. Store explanation method/version and candidate prediction so the UI cannot display an explanation from a different model.

## Compatibility and live product monitoring

An inference request must match the model's required channel set, units, rates, cycle duration and feature extractor. Structural compatibility is separate from validated physical scope. User-declared new-rig uploads remain an external-domain experiment even when schemas match; label predictions accordingly. Reject unsupported schemas instead of filling unknown sensors with zeros.

S08 applies the frozen release pipeline to each compatible completed cycle and stores the predicted pump-leakage class, model probabilities and a versioned explanation. Logistic contributions reconstruct the chosen class logit. Forest explanations show how single-feature perturbations change the predicted probability for the chosen class. The dummy model uses no sensor contributions. Serving does not read a split assignment, report source labels or change evaluation exposure. Paced replay uses deterministic source-key order and application publication timestamps. [Serving methods and fixture verification](docs/local-inference.md)

Measured monitoring is computed from real validated uploads and prediction records: rejected-cycle rate, missingness, feature histograms, model usage, runtime and error counts. Distribution comparison identifies batch/reference differences, not automatically degradation or causal drift. Show the number of cycles; suppress quantitative alerts below a documented minimum such as 50 compatible cycles. This is a proposed threshold to inspect, not a proven industrial operating point.

Performance monitoring requires accepted human labels and reports label source, delay and class coverage. Unlabeled confidence or predicted-class mix is not measured accuracy. App ingestion dates can organize activity; they do not supply missing sensor chronology. Noise injection, channel removal and synthetic drift experiments run in a separate simulation scope and never enter actual-monitoring totals.

S09 keeps operational annotations separate from archive source targets and release outcomes. Acknowledgement and pending submissions leave the current operational label untouched. A separate human decision accepts an annotation for precisely one persisted cycle. Corrections retain their source, submitter and review history. Fixture acceptance verifies the workflow with generated records. Release evaluation uses its frozen source targets and exposure ledger. [Annotation review](docs/annotation-review.md)

## Required evidence

Keep a dataset card, model card, source/split manifests, configuration ledger, development comparisons, final or exploratory evaluation status, three real error analyses, one feature ablation and serving/batch parity checks. Publish actual negative results. A model that loses to the baseline is still a valid experiment. Do not invent minimum accuracy, advance-warning, downtime-saving or fleet-generalization claims. CI runs tiny fixed fixtures; full dataset training runs locally only on explicit bounded jobs.
