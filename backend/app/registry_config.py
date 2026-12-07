"""Inputs for the explicit registry and holdout actions."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from backend.app.experiment_config import Input

Notes = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=2000)]


class FreezeRequest(Input):
    expected_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ExposureDeclaration(Input):
    status: Literal["none_declared", "known", "uncertain"]
    notes: Notes

    @model_validator(mode="after")
    def validate_notes(self):
        if self.status != "none_declared" and not self.notes:
            raise ValueError("Known or uncertain exposure requires notes.")
        return self


class EvaluationRequest(Input):
    split_protocol_id: UUID
    scope: Literal["confirmatory", "exploratory"]
    limitations: Notes
    external_exposure: ExposureDeclaration
    baseline_model_ids: list[UUID] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def validate_plan(self):
        if len(set(self.baseline_model_ids)) != len(self.baseline_model_ids):
            raise ValueError("Baseline models must be distinct.")
        if self.scope == "exploratory" and not self.limitations:
            raise ValueError("Exploratory evaluation requires a rationale.")
        return self


class ReasonRequest(Input):
    reason: Reason


class DeploymentRequest(ReasonRequest):
    model_id: UUID
    evaluation_id: UUID


class RollbackRequest(ReasonRequest):
    previous_deployment_id: UUID
