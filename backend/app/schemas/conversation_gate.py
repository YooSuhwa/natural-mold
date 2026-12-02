"""Company preferences and server-reported coverage of conversation PII protection."""

from collections.abc import Mapping
from datetime import datetime
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

SETTINGS_KEY: Final = "conversation_gate"
WEB_PUBLISHED_KEY: Final = "conversation_gate_web_published"
GateMode = Literal["off", "observe", "enforce"]
DetectionAction = Literal["redact", "block"]
RequiredDetector = Literal["common", "kr_model"]
GatePath = Literal[
    "web_ingress", "web_output", "other_web", "slack_dm", "slack_channel", "agent_api"
]
PathStatus = Literal["not_applied", "pending", "paused", "off", "observe", "enforce"]


class ConversationGateUpdate(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    web_mode: GateMode
    prohibit_original: bool
    on_detection: DetectionAction
    required_detector: RequiredDetector

    @model_validator(mode="after")
    def validate_retention(self) -> Self:
        if self.prohibit_original and self.web_mode != "enforce":
            raise ValueError("Prohibiting original storage requires enforcement")
        return self


class ConversationGateConfig(ConversationGateUpdate):
    web_mode: GateMode = "off"
    prohibit_original: bool = False
    on_detection: DetectionAction = "redact"
    required_detector: RequiredDetector = "common"


def configured_policy(settings: Mapping[str, object] | None) -> ConversationGateConfig:
    if settings is None or SETTINGS_KEY not in settings:
        return ConversationGateConfig()
    stored = ConversationGateUpdate.model_validate(settings[SETTINGS_KEY])
    return ConversationGateConfig(**stored.model_dump())


class ConversationGateSettingsOut(BaseModel):
    configured: ConversationGateConfig
    effective: dict[GatePath, PathStatus]
    policy_version: str
    updated_at: datetime
