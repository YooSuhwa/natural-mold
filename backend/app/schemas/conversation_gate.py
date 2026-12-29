"""Company preferences and server-reported coverage of conversation PII protection."""

from collections.abc import Mapping
from datetime import date, datetime
from typing import Final, Literal, Self
from uuid import UUID

from ko_pii.labels import ALL_LABELS
from pydantic import BaseModel, ConfigDict, Field, model_validator

SETTINGS_KEY: Final = "conversation_gate"
WEB_PUBLISHED_KEY: Final = "conversation_gate_web_published"
GateMode = Literal["off", "observe", "enforce"]
DetectionAction = Literal["redact", "block"]
EntityAction = Literal["observe", "redact", "block"]
OutputHold = Literal["progressive", "complete"]
DisplayRestriction = Literal["protected", "none"]
PII_ENTITIES: Final = tuple(sorted({*ALL_LABELS, "SECRET"}))
MAX_OBSERVED_COUNT: Final = 65_535
RequiredDetector = Literal["common", "kr_model"]
GatePath = Literal[
    "web_ingress",
    "web_output",
    "room_ingress",
    "room_output",
    "other_web",
    "slack_dm",
    "slack_channel",
    "agent_api",
]
ROOM_GATE_PATHS: Final = frozenset({"room_ingress", "room_output"})
PathStatus = Literal["not_applied", "pending", "paused", "off", "observe", "enforce"]


class ConversationGateUpdate(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    web_mode: GateMode
    prohibit_original: bool
    on_detection: DetectionAction
    required_detector: RequiredDetector
    entity_actions: dict[str, EntityAction] = Field(
        default_factory=dict, max_length=len(PII_ENTITIES)
    )
    output_hold: OutputHold = "progressive"
    display_restriction: DisplayRestriction = "protected"

    @model_validator(mode="after")
    def validate_retention(self) -> Self:
        if self.prohibit_original and self.web_mode != "enforce":
            raise ValueError("Prohibiting original storage requires enforcement")
        if self.display_restriction == "none" and self.web_mode == "enforce":
            raise ValueError("Enforcement always restricts what the screen shows")
        if self.entity_actions.keys() - PII_ENTITIES:
            raise ValueError("Unsupported personal data type")
        if self.prohibit_original and "observe" in self.entity_actions.values():
            raise ValueError("Prohibiting original storage requires masking or blocking each type")
        return self

    def with_existing_options(self, stored: object) -> "ConversationGateUpdate":
        """Existing clients omit the options. An explicit empty map clears overrides."""
        if isinstance(stored, ConversationGateUpdate):
            stored = stored.model_dump()
        if not isinstance(stored, Mapping):
            return self
        retained = {
            key: stored[key]
            for key in ("entity_actions", "output_hold", "display_restriction")
            if key not in self.model_fields_set and key in stored
        }
        return ConversationGateUpdate.model_validate({**self.model_dump(), **retained})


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
    supported_entities: tuple[str, ...] = PII_ENTITIES
    effective: dict[GatePath, PathStatus]
    required_detector_ready: bool | None
    policy_version: str
    updated_at: datetime


class GateFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    audit_event_id: UUID
    entity: str = Field(min_length=1, max_length=40, strict=True)
    correct: bool = Field(strict=True)


class GateReviewItem(BaseModel):
    updated_at: datetime
    audit_event_id: UUID
    message_id: UUID
    entity: str
    count: int
    correct: bool | None


class GateReviewItems(BaseModel):
    items: list[GateReviewItem]


class GateObservationDay(BaseModel):
    date: date
    entity: str
    inputs: int = 0
    outputs: int = 0
    confirmed_count: int = 0
    incorrect_count: int = 0
    false_positive_rate: float | None = None


class GateObservationSummary(BaseModel):
    days: int
    items: list[GateObservationDay]
    confirmed_count: int
    incorrect_count: int
    false_positive_rate: float | None
    can_enforce: bool
    review_required: bool
