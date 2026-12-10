"""Project ordered spend constraints into a balance and actionable recovery time."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from app.schemas.usage_limits import LimitReason, Recovery
from app.tenancy.limit_usage import LimitState


@dataclass(frozen=True, slots=True)
class Balance:
    amount: Decimal | None
    reason: LimitReason | None
    blocked: tuple[LimitState, ...]
    reasons: tuple[LimitReason, ...]
    recovery: Recovery
    retry_at: datetime | None


def balance_of(states: tuple[LimitState, ...]) -> Balance:
    remaining: list[tuple[Decimal, LimitReason]] = [
        (left, state.reason) for state in states if (left := state.remaining) is not None
    ]
    amount, reason = min(remaining, key=lambda item: item[0], default=(None, None))
    blocked = tuple(state for state in states if state.exceeded)
    reasons: tuple[LimitReason, ...] = tuple(dict.fromkeys(state.reason for state in blocked))
    recovery: Recovery = "none"
    retry_at = None
    if blocked:
        if any(state.limit == 0 for state in blocked):
            recovery = "policy_change"
        else:
            recovery = "reset"
            retry_at = max(state.period.resets_at for state in blocked)
    return Balance(amount, reason, blocked, reasons, recovery, retry_at)
