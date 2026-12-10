"""A bounded collaboration plan. All contributors start independently; later steps wait."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RoomPlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    agent_id: UUID
    purpose: Literal["opinion", "investigate", "draft", "review", "aggregate"]


class RoomCollaborationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product: Literal["opinions", "synthesis"]
    parallel: tuple[RoomPlanStep, ...] = Field(min_length=1, max_length=8)
    following: tuple[RoomPlanStep, ...] = Field(max_length=7)

    @model_validator(mode="after")
    def validate_steps(self) -> Self:
        steps = (*self.parallel, *self.following)
        if not 2 <= len(steps) <= 8 or len({step.agent_id for step in steps}) < 2:
            raise ValueError("A collaboration needs two distinct agents and two to eight steps")
        if len({step.agent_id for step in self.parallel}) != len(self.parallel):
            raise ValueError("Each parallel contributor is requested once")
        if self.product == "opinions":
            if self.following or any(step.purpose != "opinion" for step in self.parallel):
                raise ValueError("Individual opinions have no final synthesis")
        elif not self.following or any(step.purpose == "opinion" for step in steps):
            raise ValueError("Synthesis requires a dependent final step")
        elif len({(step.agent_id, step.purpose) for step in steps}) != len(steps):
            raise ValueError("A plan cannot repeat the same work for the same agent")
        return self

    @property
    def participants(self) -> set[UUID]:
        return {step.agent_id for step in (*self.parallel, *self.following)}
