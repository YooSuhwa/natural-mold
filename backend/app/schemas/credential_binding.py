"""Per-user connection and credential mode payloads (plan 9.x ``/api/credential-bindings``,
S28 credential mode; F-04)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

BindingResourceType = Literal["tool", "mcp_server"]
CredentialMode = Literal["none", "shared", "per_user"]


class CredentialBindingIn(BaseModel):
    credential_id: uuid.UUID | None = None
    profile_id: uuid.UUID | None = None
    is_default: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def require_one_account(self):
        if (self.profile_id is None) == (self.credential_id is None):
            raise ValueError("Choose one profile or credential")
        return self


class CredentialBindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    resource_type: BindingResourceType
    resource_id: uuid.UUID
    credential_id: uuid.UUID
    profile_id: uuid.UUID | None = None
    is_default: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CredentialModeIn(BaseModel):
    credential_mode: CredentialMode
    credential_definition_key: str | None = Field(default=None, max_length=80)


class CredentialModeOut(BaseModel):
    resource_type: BindingResourceType
    resource_id: uuid.UUID
    credential_mode: CredentialMode
    credential_definition_key: str | None = None
    binding_count: int = 0


__all__ = [
    "BindingResourceType",
    "CredentialBindingIn",
    "CredentialBindingOut",
    "CredentialMode",
    "CredentialModeIn",
    "CredentialModeOut",
]
