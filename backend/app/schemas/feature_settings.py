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
    editable: bool  # the user may store a value of their own


class MySettings(BaseModel):
    model_config = ConfigDict(frozen=True)
    settings: tuple[MySetting, ...]


class MySettingsPatch(BaseModel):
    """``null`` clears the user's own value so the default applies again."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    values: dict[str, SettingValue | None]


class FeatureRow(SettingState):
    stored: bool | None  # what this layer saved; ``None`` follows the layer above
    own: bool  # what this layer says by itself: its saved value, else what it follows
    allowed_above: bool  # whether the layers above leave the feature on


class FeatureChange(BaseModel):
    model_config = ConfigDict(frozen=True)
    key: str
    before: bool | None
    after: bool | None
    actor_email: str | None
    at: datetime


class FeatureSettingsView(BaseModel):
    model_config = ConfigDict(frozen=True)
    features: tuple[FeatureRow, ...]
    history: tuple[FeatureChange, ...]
    updated_at: datetime


class FeatureUpdate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    value: bool | None
