"""Validated, versioned inputs for the first development search."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

FEATURE_KIND = "extract_features"
EXPERIMENT_KIND = "development_experiment"
EVALUATION_KIND = "release_evaluation"
INFERENCE_KIND = "inference_batch"
MONITORING_KIND = "monitoring_run"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class FeatureRequest(Input):
    extractor_version: Literal["hydraulic-features-v1"]
    profile: Literal["low_memory_v1", "full_physical_v1"]


class SplitRequest(Input):
    dataset_id: UUID
    method: Literal["cycle_stratified", "cycle_index_sensitivity"]
    seed: int = Field(ge=-(2**31), lt=2**31, strict=True)
    holdout_fraction: float = Field(ge=0.1, le=0.3, strict=True)
    cv_folds: int = Field(ge=3, le=5, strict=True)


class Dummy(Input):
    algorithm: Literal["dummy"]


class Logistic(Input):
    algorithm: Literal["logistic_regression"]
    regularization_c: float = Field(default=1.0, gt=0, le=100, strict=True)


class Forest(Input):
    algorithm: Literal["random_forest"]
    n_estimators: int = Field(default=32, ge=10, le=128, strict=True)
    max_depth: int = Field(default=5, ge=1, le=8, strict=True)


Candidate = Annotated[Dummy | Logistic | Forest, Field(discriminator="algorithm")]


class ResourceBudget(Input):
    cpu_threads: int = Field(ge=1, le=2, strict=True)
    max_seconds: int = Field(ge=30, le=3600, strict=True)
    max_candidates: int = Field(ge=1, le=5, strict=True)


class ExperimentRequest(Input):
    feature_set_id: UUID
    split_protocol_id: UUID
    candidates: list[Candidate] = Field(min_length=1, max_length=5)
    resource_budget: ResourceBudget

    @model_validator(mode="after")
    def validate_search(self):
        configs = {item.model_dump_json() for item in self.candidates}
        if len(configs) != len(self.candidates) or len(configs) > self.resource_budget.max_candidates:
            raise ValueError("Candidate configurations must be distinct and within the declared budget.")
        return self
