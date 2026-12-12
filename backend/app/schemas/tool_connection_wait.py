"""REST view of a chat request held until its tool connection is in place (2-7)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ToolConnectionWaitResponse(BaseModel):
    """``requirements`` are public (``to_public``). ``input_text`` is the sent text (no
    attachments) of an input wait that ended expired or canceled, or of a retry wait that
    ended superseded, so the card can put it back in the composer."""

    model_config = ConfigDict(frozen=True)

    wait_id: uuid.UUID
    target_kind: str
    status: str
    continuation: str | None
    last_outcome: str | None
    continuation_run_id: uuid.UUID | None
    requirements: list[dict[str, Any]]
    expires_at: datetime
    input_text: str | None


class QueueConnectionWait(BaseModel):
    """The active input wait holding a pending queue item."""

    model_config = ConfigDict(frozen=True)

    wait_id: uuid.UUID
    status: str
