from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class UnitPrice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    amount: str = Field(pattern=r"^(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?$")
    currency: Literal["USD"]


class CompanySearch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["bound", "disabled"]
    credential_id: UUID | None = None
    unit_price: UnitPrice | None = None

    @model_validator(mode="after")
    def check_key(self) -> Self:
        if (self.mode == "bound") != bool(self.credential_id):
            raise ValueError("Check selected credential")
        return self
