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
    # The user's own saved value; ``None`` follows the layers above. It stays as saved while
    # a layer above keeps the setting from applying, so the screen can show the choice.
    stored: SettingValue | None = None


class MySettings(BaseModel):
    model_config = ConfigDict(frozen=True)
    settings: tuple[MySetting, ...]
    inbox_agent_sources_enabled: bool
    # Whether an instruction for the working run may carry attachments and references.
    steer_attachments_enabled: bool = False


class MySettingsPatch(BaseModel):
    """``null`` clears the user's own value so the default applies again."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    values: dict[str, SettingValue | None]


class FeatureRow(SettingState):
    stored: bool | None  # what this layer saved; ``None`` follows the layer above
    own: bool  # what this layer says by itself: its saved value, else what it follows
    allowed_above: bool  # whether the layers above leave the feature on


class LimitRow(SettingState):
    """A value picked from a list (a count, a number of minutes) at this layer."""

    stored: str | None  # what this layer saved; ``None`` follows the layer above
    choices: tuple[str, ...]
    # The features the limit belongs to. ``active`` is false while none of them is on:
    # the value is kept but not in use, and ``reason`` / ``blocked_by`` say why
    # (``requires:<feature>`` and the layer that has that feature off).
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

    ``ready`` with no package still runs every skill in a per-call environment.
    """

    model_config = ConfigDict(frozen=True)
    readiness: Literal[
        "ready",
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
    # Only while the installation switch is on; off, the setting row already says so.
    workspace: WorkspaceReadiness | None = None


class FeatureUpdate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    value: SettingValue | None
