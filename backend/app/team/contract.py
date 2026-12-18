import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid4


def new_reference() -> UUID:
    """Use random tool references that cannot be mistaken for a phone number."""
    while True:
        value = uuid4()
        if not re.search(r"[0-9]{7}", value.hex):
            return value


class Direction(StrEnum):
    parent = "team_parent"
    peer = "team_peer"


@dataclass(frozen=True, slots=True)
class Grants:
    team_parent: bool = False
    team_peer: bool = False

    def permits(self, direction: Direction) -> bool:
        return self.team_parent if direction == Direction.parent else self.team_peer


def allowed(
    direction: Direction, source_pin: Grants, source: Grants, target_pin: Grants, target: Grants
) -> bool:
    return all(g.permits(direction) for g in (source_pin, source, target_pin, target))


def validate_text(kind: str, text: str, required: bool) -> None:
    if (
        kind not in {"report", "share", "question", "reply", "decision", "skip"}
        or (required and kind != "question")
        or not text.strip()
        or len(text) > 4000
        or "\x00" in text
    ):
        raise ValueError("invalid_team_input")
    text.encode()


def action(kind: str, state: str, *, blocked: bool, matching: bool) -> str:
    if state not in {"running", "idle", "queued", "waiting", "children"}:
        return "reject"
    if kind in ("report", "share") and (blocked or state != "running"):
        return "history"
    if blocked:
        return "hold"
    if state in ("running", "queued"):
        return "next"
    if kind == "question":
        return "hold" if state == "waiting" else "start"
    return "resume" if matching and state == "waiting" else "hold"


def deadline(created: datetime, now: datetime, *limits: datetime | None) -> datetime:
    if now < created or now >= created + timedelta(minutes=5):
        raise ValueError("question_expired")
    end = min([now + timedelta(hours=24), *(limit for limit in limits if limit is not None)])
    if now >= end:
        raise ValueError("task_expired")
    return end


@dataclass(frozen=True, slots=True)
class Recovery:
    live: bool
    authorized: bool
    materialized: bool
    digest: bool
    queued: bool
    sent: bool
    confirmed: bool
    proven_unsent: bool
    replacements: int

    def resolve(self) -> str:
        if self.live:
            return "leave"
        if not self.authorized:
            return "close"
        if self.materialized != self.digest:
            return "review"
        if self.confirmed:
            return "restore"
        if self.sent or not self.proven_unsent:
            return "review"
        if self.materialized:
            return "replace" if self.replacements == 0 else "review"
        return "reclaim" if self.queued else "review"
