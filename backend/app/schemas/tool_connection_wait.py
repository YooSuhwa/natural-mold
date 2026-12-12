"""REST view of a chat request held until its tool connection is in place (2-7)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ToolConnectionWaitResponse(BaseModel):
    """``requirements`` are public (``to_public``). ``input_text`` is the sent text (no
    attachments) of an input wait that ended expired or canceled, or of a retry wait that
    ended superseded, so the card can put it back in the composer. A retry wait the user's
    own retry ended is ``superseded`` with ``continuation`` ``retry_submitted`` and has no
    ``input_text``: that retry carries the text on.

    ``check_requested`` is whether a check was ever asked for (``check_seq > 0``): the
    card's check, or a credential or binding save on any tab or device. It stays false
    through the wait's creation and the check job's own checks, so a card shows that the
    connection is still missing only after a check was asked for (2-5, 2-A7)."""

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
    check_requested: bool


class QueueConnectionWait(BaseModel):
    """The active input wait holding a pending queue item."""

    model_config = ConfigDict(frozen=True)

    wait_id: uuid.UUID
    status: str
