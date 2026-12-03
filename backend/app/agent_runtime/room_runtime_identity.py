"""Nonsecret room assignment identity pinned by prepared leases and chat recovery."""

from dataclasses import fields
from uuid import UUID

from app.authz.room_execution_context import RoomExecutionContext


def room_execution_identity(context: RoomExecutionContext) -> dict[str, str | int | bool | None]:
    """Canonicalize every persisted identity field of the server-issued capability."""
    result: dict[str, str | int | bool | None] = {}
    for field in fields(context):
        value = getattr(context, field.name)
        if isinstance(value, UUID):
            result[field.name] = str(value)
        elif value is None or isinstance(value, (str, int)):
            result[field.name] = value
        else:
            raise ValueError("unsupported room execution identity field")
    return result
