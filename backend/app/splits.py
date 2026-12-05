"""Deterministic cycle assignments and leakage audits for hydraulic features."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from math import isfinite
import re

from backend.app.archives import MATRIX_FORMAT, SAFE_CYCLE_KEY
from backend.app.compatibility import DURATION_SECONDS
from backend.app.features import FeatureBatch, FeatureSource, feature_columns


CLASSES = (0, 1, 2)
STRATIFIED = "cycle_stratified"
SENSITIVITY = "cycle_index_sensitivity"
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class CycleAssignment:
    cycle_key: str
    canonical_group_sha256: str
    validation_fold: int | None  # None designates the final holdout.


@dataclass(frozen=True)
class WindowAssignment:
    cycle_key: str
    start_seconds: float
    end_seconds: float
    validation_fold: int | None


@dataclass(frozen=True)
class ClassSupport:
    # Each support tuple follows the label order 0, 1, 2.
    development: tuple[int, ...]
    holdout: tuple[int, ...]
    validation_folds: tuple[tuple[int, ...], ...]


@dataclass(frozen=True)
class SplitManifest:
    method: str
    seed: int
    holdout_fraction: float
    cv_folds: int
    source_sha256: str
    extractor_version: str
    feature_profile: str
    predictor_columns: tuple[str, ...]
    assignments: tuple[CycleAssignment, ...]
    support: ClassSupport
    limitations: tuple[str, ...]

    def to_bytes(self) -> bytes:
        """Serialize the versioned assignment artifact without raw signals or row targets."""
        payload = {"schema_version": 1, **asdict(self)}
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

    @property
    def assignment_sha256(self) -> str:
        return sha256(self.to_bytes()).hexdigest()


def validate_options(method: str, seed: int, holdout_fraction: float, cv_folds: int) -> None:
    if method not in (STRATIFIED, SENSITIVITY):
        raise ValueError("Unsupported cycle split method.")
    if type(seed) is not int or not -(2**31) <= seed < 2**31:
        raise ValueError("The split seed must fit a signed 32-bit integer.")
    if type(holdout_fraction) not in (int, float) or not 0.1 <= holdout_fraction <= 0.3:
        raise ValueError("The requested holdout fraction must be between 0.1 and 0.3.")
    if type(cv_folds) is not int or not 3 <= cv_folds <= 5:
        raise ValueError("The number of development folds must be between 3 and 5.")


def split_inputs(batch: FeatureBatch, source: FeatureSource) -> tuple[dict[str, str], dict[str, int]]:
    if batch.columns != feature_columns(batch.profile, batch.extractor_version):
        raise ValueError("Predictors must match the ordered extractor allowlist.")
    if not SHA256_PATTERN.fullmatch(batch.source_sha256):
        raise ValueError("A valid archive SHA-256 is required.")
    if not isinstance(source, FeatureSource) or (source.source_sha256, source.archive_format) != (
        batch.source_sha256, batch.archive_format
    ):
        raise ValueError("Predictors and source metadata must come from the same archive and format.")
    parents = {}
    for row in batch.rows:
        if (not SAFE_CYCLE_KEY.fullmatch(row.cycle_key) or row.cycle_key in parents
                or not SHA256_PATTERN.fullmatch(row.canonical_group_sha256)):
            raise ValueError("Feature rows require unique cycle keys and canonical group hashes.")
        if len(row.predictors) != len(batch.columns) or not all(map(isfinite, row.predictors)):
            raise ValueError("Feature rows must contain exactly the approved finite predictor values.")
        parents[row.cycle_key] = row.canonical_group_sha256
    labels = {}
    group_labels = {}
    for cycle in source.cycles:
        key, label = cycle.source_cycle_key, cycle.source_pump_leakage
        if key not in parents or key in labels:
            raise ValueError("Feature and source cycle identities must match exactly.")
        if type(label) is not int or label not in CLASSES:
            raise ValueError("Every cycle in a split needs a pump-leakage label in {0, 1, 2}.")
        if group_labels.setdefault(parents[key], label) != label:
            raise ValueError("Cycles in the same canonical group have conflicting pump-leakage labels.")
        labels[key] = label
    if not parents or parents.keys() != labels.keys():
        raise ValueError("Feature and source cycle identities must match exactly.")
    return parents, labels


def support_for(assignments: tuple[CycleAssignment, ...], labels: dict[str, int], cv_folds: int) -> ClassSupport:
    counts = Counter((item.validation_fold, labels[item.cycle_key]) for item in assignments)
    validation = tuple(tuple(counts[fold, label] for label in CLASSES) for fold in range(cv_folds))
    return ClassSupport(
        tuple(map(sum, zip(*validation))), tuple(counts[None, label] for label in CLASSES), validation,
    )


def stratify(parents: dict[str, str], labels: dict[str, int], seed: int,
             fraction: float, folds: int) -> dict[str, int | None]:
    by_class = defaultdict(set)
    for key, group in parents.items():
        by_class[labels[key]].add(group)

    group_folds = {}
    for label in CLASSES:
        groups = sorted(by_class[label], key=lambda group: (sha256(f"{seed}:{group}".encode()).digest(), group))
        if len(groups) < folds + 1:
            raise ValueError(f"Class {label} needs at least {folds + 1} distinct cycle groups.")
        holdout = min(len(groups) - folds, max(1, int(len(groups) * fraction + 0.5)))
        group_folds.update((group, None) for group in groups[:holdout])
        group_folds.update((group, i % folds) for i, group in enumerate(groups[holdout:]))
    return {key: group_folds[group] for key, group in parents.items()}


def cycle_index_partition(parents: dict[str, str], source: FeatureSource,
                          fraction: float, folds: int) -> dict[str, int | None]:
    source_order = tuple(item.source_cycle_key for item in source.cycles)
    if source.archive_format != MATRIX_FORMAT or source_order != tuple(str(i) for i in range(1, len(parents) + 1)):
        raise ValueError("Cycle-index sensitivity requires the original matrix row order.")
    development = len(parents) - max(1, int(len(parents) * fraction + 0.5))
    if development < folds:
        raise ValueError("There are too few development cycles for the requested folds.")
    return {key: i * folds // development if i < development else None for i, key in enumerate(source_order)}


def build_split(
    batch: FeatureBatch, source: FeatureSource, *, seed: int, holdout_fraction: float, cv_folds: int,
    method: str = STRATIFIED,
) -> SplitManifest:
    validate_options(method, seed, holdout_fraction, cv_folds)
    parents, labels = split_inputs(batch, source)
    manifest = _make_manifest(batch, source, parents, labels, method, seed, holdout_fraction, cv_folds)
    check_assignments(manifest, parents, labels)
    return manifest


def _make_manifest(
    batch: FeatureBatch, source: FeatureSource, parents: dict[str, str], labels: dict[str, int],
    method: str, seed: int, holdout_fraction: float, cv_folds: int,
) -> SplitManifest:
    limitations = ("Disjoint cycles do not establish independence or new-rig validity.",)
    if method == STRATIFIED:
        folds = stratify(parents, labels, seed, holdout_fraction, cv_folds)
        limitations += ("The requested fraction applies per class to distinct cycle groups. Cycle fractions can differ.",)
    else:
        folds = cycle_index_partition(parents, source, holdout_fraction, cv_folds)
        limitations += ("Matrix row order is used for sensitivity only. The seed has no effect.",)
    assignments = tuple(CycleAssignment(key, parents[key], folds[key]) for key in sorted(parents))
    support = support_for(assignments, labels, cv_folds)
    if method == SENSITIVITY and (0 in support.holdout or any(0 in fold for fold in support.validation_folds)):
        limitations += ("One or more partitions lack class support. Counts show the missing classes.",)
    return SplitManifest(
        method, seed, holdout_fraction, cv_folds, batch.source_sha256, batch.extractor_version,
        batch.profile, tuple(column.name for column in batch.columns), assignments, support, limitations,
    )


def load_split(payload: bytes, batch: FeatureBatch, source: FeatureSource) -> SplitManifest:
    """Reproduce a saved manifest from validated inputs and require identical canonical bytes."""
    try:
        record = json.loads(payload)
        options = {key: record[key] for key in ("method", "seed", "holdout_fraction", "cv_folds")}
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("Invalid split manifest JSON or missing split options.") from None
    manifest = build_split(batch, source, **options)
    if manifest.to_bytes() != payload:
        raise ValueError("Saved bytes do not reproduce the declared cycle split manifest.")
    return manifest


def check_assignments(manifest: SplitManifest, parents: dict[str, str], labels: dict[str, int]) -> dict[str, int | None]:
    assigned = {}
    group_folds = {}
    for item in manifest.assignments:
        key, group, fold = item.cycle_key, item.canonical_group_sha256, item.validation_fold
        if key in assigned or key not in parents or parents[key] != group:
            raise ValueError("A split must assign each source cycle and its canonical group exactly once.")
        if fold is not None and (type(fold) is not int or not 0 <= fold < manifest.cv_folds):
            raise ValueError("The split contains an invalid development fold.")
        if group_folds.setdefault(group, fold) != fold:
            raise ValueError("A canonical cycle group crosses development folds or the final holdout boundary.")
        assigned[key] = fold
    if assigned.keys() != parents.keys() or set(assigned.values()) != {None, *range(manifest.cv_folds)}:
        raise ValueError("Every cycle and each non-empty development or holdout partition must be present.")
    if manifest.support != support_for(manifest.assignments, labels, manifest.cv_folds):
        raise ValueError("Recorded class support differs from the cycle assignments.")
    if manifest.method == STRATIFIED and (
        0 in manifest.support.holdout or any(0 in fold for fold in manifest.support.validation_folds)
    ):
        raise ValueError("A stratified split must include every class in every partition.")
    return assigned


def audit_split(
    manifest: SplitManifest, batch: FeatureBatch, source: FeatureSource,
    *, windows: tuple[WindowAssignment, ...] = (),
) -> None:
    """Reject cycle/alias leakage, invalid window placement, and predictor schema tampering."""
    validate_options(manifest.method, manifest.seed, manifest.holdout_fraction, manifest.cv_folds)
    parents, labels = split_inputs(batch, source)
    if (manifest.source_sha256, manifest.extractor_version, manifest.feature_profile, manifest.predictor_columns) != (
        batch.source_sha256, batch.extractor_version, batch.profile, tuple(column.name for column in batch.columns)
    ):
        raise ValueError("Split lineage and predictor allowlist must match the feature batch.")
    assigned = check_assignments(manifest, parents, labels)
    expected = _make_manifest(batch, source, parents, labels, manifest.method, manifest.seed,
                              manifest.holdout_fraction, manifest.cv_folds)
    if manifest.to_bytes() != expected.to_bytes():
        raise ValueError("Manifest fields do not reproduce the declared cycle split.")
    for window in windows:
        fold = window.validation_fold
        if (not 0 <= window.start_seconds < window.end_seconds <= DURATION_SECONDS
                or fold is not None and type(fold) is not int
                or window.cycle_key not in assigned or assigned[window.cycle_key] != fold):
            raise ValueError("A window must stay within its native cycle and inherit its development fold or holdout.")
