"""Server-side adapter doubles. No feature provider dependencies."""

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from uuid import UUID

from app.authz.execution_access import Pins
from app.services.execution_contract.effects import Intent
from app.services.execution_contract.identity import digest


@dataclass(frozen=True)
class Tool:
    server: UUID
    name: str
    destination: str
    version: int
    required: bool
    path: UUID
    origin: str

    def intent(self, call: str, args_digest: str) -> Intent:
        return Intent(
            call,
            call,
            "tool",
            args_digest,
            digest(
                [
                    str(self.server),
                    self.name,
                    self.destination,
                    self.version,
                    self.required,
                    str(self.path),
                    self.origin,
                ]
            ),
            "key",
        )


@dataclass(frozen=True)
class Inspection:
    revision: UUID
    inspection: UUID
    tree_hash: str
    state: str
    expires: datetime

    def pins(self, pins: Pins, live_hash: str, now: datetime) -> Pins:
        return replace(
            pins,
            held=self.state != "valid" or now >= self.expires,
            files=((self.tree_hash, live_hash),),
        )


def approval(pins: Pins, intent: Intent, approved: Intent) -> Pins:
    def signature(i: Intent) -> str:
        return digest([i.call_id, i.plan, i.arguments, i.item])

    return replace(pins, plan_digest=signature(intent), approved_digest=signature(approved))


@dataclass
class Delivery:
    sender: UUID
    recipient: UUID
    created: datetime
    received: dict[UUID, datetime] = field(default_factory=dict)
    consumed: set[UUID] = field(default_factory=set)

    def receive(self, key: UUID, now: datetime) -> bool:
        if key in self.received or not self.created <= now < self.created + timedelta(minutes=5):
            return False
        self.received[key] = now
        return True

    def consume(self, key: UUID, now: datetime, *, waiting: bool, deadline: datetime) -> bool:
        if waiting or key not in self.received or key in self.consumed:
            return False
        if not self.received[key] <= now < min(deadline, self.received[key] + timedelta(hours=24)):
            return False
        self.consumed.add(key)
        return True
