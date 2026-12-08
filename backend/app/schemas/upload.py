"""Schemas for chat message file uploads (P1-7 attachments)."""

from __future__ import annotations

import uuid

from pydantic import BaseModel

from app.schemas.timestamp import UtcDatetime


class UploadResponse(BaseModel):
    id: uuid.UUID
    filename: str
    mime_type: str
    size_bytes: int
    url: str
    created_at: UtcDatetime

    model_config = {"from_attributes": True}
