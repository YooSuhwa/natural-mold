from typing import Literal

from pydantic import BaseModel

PreviewPath = Literal["web_ingress", "web_output", "slack_dm", "slack_channel"]


class PreviewDecision(BaseModel):
    decision: Literal["allowed", "observed", "redacted", "blocked", "paused", "not_applied"]
    text: str | None = None


class PreviewChange(BaseModel):
    before: PreviewDecision
    after: PreviewDecision


class ConversationGatePreview(BaseModel):
    sample: str
    paths: dict[PreviewPath, PreviewChange]
