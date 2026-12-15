from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, PrivateAttr


class OfficeWorkMoment(BaseModel):
    state: str
    at: datetime


class OfficePlanItem(BaseModel):
    content: str
    status: Literal["pending", "in_progress", "completed"]


class OfficeToolStep(BaseModel):
    name: str
    status: Literal["running", "completed", "failed"]
    at: datetime


class OfficeWorkRun(BaseModel):
    id: UUID
    status: str
    started_at: datetime
    plan: list[OfficePlanItem]
    tools: list[OfficeToolStep]


class OfficeWorkRecord(BaseModel):
    assignment_id: UUID
    attempt_no: int
    moments: list[OfficeWorkMoment]
    runs: list[OfficeWorkRun]
    _private_moments: bool = PrivateAttr(default=False)

    def set_requester_moments(self, moments: list[OfficeWorkMoment]) -> None:
        self.moments = moments
        self._private_moments = bool(moments)

    @property
    def requires_detail(self) -> bool:
        return bool(self.runs) or self._private_moments
