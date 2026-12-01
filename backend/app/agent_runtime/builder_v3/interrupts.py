"""Projection of the builder's own review slots onto the chat decision contract."""

from typing import Any

from app.schemas.conversation_resume import Decision

BUILDER_REVIEW = "moldy_builder_review"


def builder_review_payload(raw: dict[str, Any]) -> dict[str, Any] | None:
    kind, phase = raw.get("type"), raw.get("phase")
    if kind == "approval" and type(phase) is int and phase in (3, 4, 5, 8):
        name, choices = "builder_review", ["approve", "reject"]
    elif kind in ("image_choice", "image_approval") and phase == 6:
        name, choices = kind, ["respond"]
    else:
        return None
    return {
        "action_requests": [{"name": name, "args": {"phase": phase}}],
        "review_configs": [{"action_name": name, "allowed_decisions": choices}],
    }


def decisions_to_builder_response(decisions: list[Decision]) -> Any:
    """Translate common approval decisions into the builder graph response."""
    if not decisions:
        return None
    first = decisions[0]
    if first.type == "approve":
        return {"approved": True}
    if first.type == "reject":
        return {"approved": False, "revision_message": first.message or ""}
    if first.type == "respond":
        return first.message or ""
    if first.type == "edit":
        # builder edit 미사용 — approve fallback (graph 행동은 동일)
        return {"approved": True}
    return None
