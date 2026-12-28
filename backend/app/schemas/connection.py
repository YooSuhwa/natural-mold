from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.connections.contracts import Kind, Status
from app.schemas.credential import CredentialFieldSchema
from app.schemas.credential_binding import BindingResourceType
from app.schemas.markers import check_reserved_marker

type Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
type Scope = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"^[!-~]+$")]


class ConnectionResource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: BindingResourceType
    id: UUID


class ConnectionUse(BaseModel):
    resource_type: BindingResourceType
    resource_id: UUID
    resource_name: str | None = None
    is_default: bool


class ConnectionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    provider_key: str
    definition_key: str
    label: str
    account_hint: str | None
    status: Status
    is_default: bool
    used_by: list[ConnectionUse] = Field(default_factory=list)


class Reconnect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: list[Scope] = Field(default_factory=list, max_length=64)


class BeginConnection(Reconnect):
    definition_key: str = Field(min_length=1, max_length=80)
    label: Label
    provider_key: str = Field(default="moldy", min_length=1, max_length=40)
    resource: ConnectionResource | None = None

    @field_validator("label")
    @classmethod
    def checked_label(cls, value: str) -> str:
        check_reserved_marker(value, "label")
        return value


class EditConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Label | None = None
    is_default: StrictBool | None = None

    @model_validator(mode="after")
    def valid_patch(self) -> Self:
        if self.label is None and self.is_default is None:
            raise ValueError("바꿀 이름이나 기본 계정 여부를 입력해 주세요.")
        if self.label is not None:
            check_reserved_marker(self.label, "label")
        return self


class ConnectionData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: dict[str, JsonValue] = Field(max_length=100, repr=False)


class ConnectionForm(BaseModel):
    connection_id: UUID
    kind: Literal["form"] = "form"
    fields: list[CredentialFieldSchema]


class ConnectionRedirect(BaseModel):
    connection_id: UUID
    kind: Literal["redirect"] = "redirect"
    authorization_url: str = Field(repr=False)
    state: str = Field(repr=False)


class ConnectionActive(BaseModel):
    connection_id: UUID
    kind: Literal["active"] = "active"


class ConnectionRemoved(BaseModel):
    revoked_upstream: bool | Literal["unsupported"]


class CatalogItem(BaseModel):
    provider_key: str
    name: str
    definition_key: str
    display_name: str


class ConnectionCatalog(BaseModel):
    enabled: bool
    items: list[CatalogItem]


class ProviderSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class ProviderView(ProviderSetting):
    provider_key: str
    name: str
    kind: Kind
    token_storage: str
    docs_url: str


class ProviderList(BaseModel):
    items: list[ProviderView]
