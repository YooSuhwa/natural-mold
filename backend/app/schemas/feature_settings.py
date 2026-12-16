"""Feature settings as the screens read and write them (``app.feature_settings``)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

SettingLayer = Literal["operator", "company", "organization", "user"]
SettingValue = bool | str


class SettingState(BaseModel):
    """What applies, which layer decided it and, when off, which layer blocks it."""

    model_config = ConfigDict(frozen=True)
    key: str
    value: SettingValue
    source: SettingLayer | Literal["default"]
    blocked_by: SettingLayer | None = None
    reason: str | None = None


class MySetting(SettingState):
    choices: tuple[SettingValue, ...]
    editable: bool
    stored: SettingValue | None = None


class MySettings(BaseModel):
    model_config = ConfigDict(frozen=True)
    settings: tuple[MySetting, ...]
    inbox_agent_sources_enabled: bool
    steer_attachments_enabled: bool = False


class MySettingsPatch(BaseModel):
    """``null`` clears the user's own value so the default applies again."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    values: dict[str, SettingValue | None]


class FeatureRow(SettingState):
    stored: bool | None
    own: bool
    allowed_above: bool


class LimitRow(SettingState):
    """A value picked from a list (a count, a number of minutes) at this layer."""

    stored: str | None
    choices: tuple[str, ...]
    applies_to: tuple[str, ...] = ()
    active: bool = True


class FeatureChange(BaseModel):
    model_config = ConfigDict(frozen=True)
    key: str
    before: SettingValue | None
    after: SettingValue | None
    actor_email: str | None
    at: datetime


class WorkspaceReadiness(BaseModel):
    """Whether the installation's measurement lets conversation workspaces be reused (D2).

    approved_packages counts operator-measured packages. Personal Docker evaluates
    eligibility at each call and has no preapproved list.
    """

    model_config = ConfigDict(frozen=True)
    readiness: Literal[
        "ready",
        "personal_docker",
        "image_not_pinned",
        "no_evidence",
        "evidence_invalid",
        "profile_mismatch",
        "not_better",
    ]
    approved_packages: int


class FeatureSettingsView(BaseModel):
    model_config = ConfigDict(frozen=True)
    features: tuple[FeatureRow, ...]
    limits: tuple[LimitRow, ...] = ()
    history: tuple[FeatureChange, ...]
    updated_at: datetime
    workspace: WorkspaceReadiness | None = None


class FeatureUpdate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    value: SettingValue | None
