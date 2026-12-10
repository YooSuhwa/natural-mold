from datetime import datetime

from pydantic import BaseModel, Field, SecretStr


class AccountMailView(BaseModel):
    active_from: str | None = None
    candidate_from: str | None = None
    test_recipient: str | None = None
    status: str = "unset"
    tested_at: datetime | None = None


class SaveCandidate(BaseModel):
    sender: str = Field(min_length=1, max_length=320)
    api_key: SecretStr = Field(min_length=1, max_length=256)


class ConfirmCandidate(BaseModel):
    receipt: SecretStr = Field(min_length=1, max_length=128)
