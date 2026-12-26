from __future__ import annotations

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.llm_gateway.routing import RoutingPolicy, Tier


class ModelRoutingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["off", "observe", "on"]
    light_model_id: UUID | None = None
    heavy_model_id: UUID | None = None
    classifier_model_id: UUID | None = None
    org_ids: tuple[UUID, ...] | None = Field(default=None, min_length=1)


class ModelRoutingUpdate(ModelRoutingSettings):
    strong_model_id: UUID | None = None

    @model_validator(mode="after")
    def check_tiers(self) -> Self:
        if {
            "heavy_model_id",
            "strong_model_id",
        } <= self.model_fields_set and self.heavy_model_id != self.strong_model_id:
            raise ValueError("상위 모델은 하나만 선택하세요.")
        if self.mode != "off" and not (
            self.light_model_id or self.heavy_model_id or self.strong_model_id
        ):
            raise ValueError("가벼운 모델 또는 상위 모델을 선택하세요.")
        return self

    def policy(self, previous: RoutingPolicy) -> RoutingPolicy:
        return previous.model_copy(
            update={
                "mode": self.mode,
                "light_model_id": self.light_model_id,
                "strong_model_id": self.heavy_model_id or self.strong_model_id,
                "classifier_model_id": self.classifier_model_id,
                "org_ids": tuple(sorted(set(self.org_ids))) if self.org_ids else None,
            }
        )


class RoutingOrganization(BaseModel):
    id: UUID
    name: str


class RoutingModel(BaseModel):
    id: UUID
    name: str
    provider: str
    org_ids: tuple[UUID, ...]


class ModelRoutingView(ModelRoutingSettings):
    models: tuple[RoutingModel, ...]
    organizations: tuple[RoutingOrganization, ...]
    updated_at: datetime
    version: int


class TierCount(BaseModel):
    tier: Tier
    reason: str
    runs: int


class ModelRoutingSummary(BaseModel):
    runs: int
    by_tier: list[TierCount]
    priced_runs: int
    saved_usd: float
    classifier_usd: float
