"""Projection of the builder's own review slots onto the chat decision contract."""

from typing import Any

from app.schemas.conversation_resume import Decision

BUILDER_REVIEW = "moldy_builder_review"
AVATAR_PROPOSAL = "avatar_proposal"
AVATAR_CARD_FIELDS = ("card_id", "proposal_revision", "appearance")


def builder_review_payload(raw: dict[str, Any]) -> dict[str, Any] | None:
    kind, phase = raw.get("type"), raw.get("phase")
    if kind == "approval" and type(phase) is int and phase in (3, 4, 5, 8):
        name, choices = "builder_review", ["approve", "reject"]
    elif kind in ("image_choice", "image_approval", AVATAR_PROPOSAL) and phase == 6:
        name, choices = kind, ["respond"]
    else:
        return None
    args: dict[str, Any] = {"phase": phase}
    if kind == AVATAR_PROPOSAL:
        args.update({key: raw.get(key) for key in AVATAR_CARD_FIELDS})
    return {
        "action_requests": [{"name": name, "args": args}],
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
        return {"approved": True}
    return None
