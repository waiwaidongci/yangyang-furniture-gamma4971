from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.domain.contract import Parameters
from src.enums import RunState


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: UUID
    parameters: Parameters = Parameters()


class RunItem(BaseModel):
    id: UUID
    dataset_id: UUID
    state: RunState
    parameters: Parameters
    attempts: int
    created_at: datetime
    finished_at: datetime | None
    failure: str | None


class RunDetail(RunItem):
    report: dict[str, Any] | None


class ClaimDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=48)
    action: Literal["start", "late", "new", "claim"] = "start"
    ml: float | None = Field(None, ge=0, le=8000)
    cups: int | None = Field(None, ge=0, le=500)
    estimate_ml: float | None = Field(None, ge=0, le=8000)
    portion_ml: int | None = Field(None, ge=25, le=8000)
    fabric: str | None = Field(None, min_length=1, max_length=32)
    queue_hours: float | None = Field(None, ge=0, le=72)
    multiplier: float | None = Field(None, gt=0, le=5)
    coverage: float | None = Field(None, ge=0, le=1)
    tier_qualified: bool | None = None

    @model_validator(mode="after")
    def action_carries_its_data(self):
        if self.action == "claim" and self.ml is None and self.cups is None:
            raise ValueError("A claim needs ml or cups.")
        if self.action == "late" and self.portion_ml is None and self.estimate_ml is None:
            raise ValueError("A late record needs portion_ml or estimate_ml.")
        return self

    def decision(self) -> dict[str, Any]:
        """Only the fields that change an order; extra request data is dropped."""
        payload = {
            "id": self.id, "action": self.action,
            "ml": self.ml, "cups": self.cups, "estimate_ml": self.estimate_ml,
            "portion_ml": self.portion_ml, "fabric": self.fabric,
            "queue_hours": self.queue_hours, "multiplier": self.multiplier,
            "coverage": self.coverage, "tier_qualified": self.tier_qualified,
        }
        return {key: value for key, value in payload.items() if value is not None}


class LedgerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capacity: int = Field(ge=0, le=500)
    confirmed: list[ClaimDecision] = Field(default_factory=list, max_length=50)


class ReadbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chair_id: str = Field(min_length=1, max_length=48)
    capacity: int = Field(0, ge=0, le=500)
    confirmed: list[ClaimDecision] = Field(default_factory=list, max_length=50)


class LedgerView(BaseModel):
    model_config = ConfigDict(extra="allow")
    capacity_unit: str
    capacity: int
    capacity_ml: int
    issued_ml: int
    portioned_ml: int
    remaining_ml: int
    remaining_cups: int
    reserved_for_shortfall_ml: int
    shortfall_ml: int
    milliliters_by_fabric: dict[str, int]
    chairs: list[dict[str, Any]]
    items: list[dict[str, Any]]
    deferred_portion_ids: list[str]
    trial_application_ids: list[str]
    stopped_ids: list[str]
    reissued_ids: list[str]
    late_ids: list[str]
    state: dict[str, Any]


class ReadbackView(BaseModel):
    model_config = ConfigDict(extra="allow")
    chair: dict[str, Any]
    remaining_ml: int
    remaining_cups: int
    state: dict[str, Any]
