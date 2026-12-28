"""Identities the server wrote into a private delivery, read only from where it writes them."""

from __future__ import annotations

import re
from typing import Any, Final

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_NODE = r"(?:[A-Za-z_.]|[0-9](?![0-9]))+"
_STEP = rf"{_NODE}:{_UUID}(?:\|[1-9][0-9]?)?"
_INTERRUPT: Final = re.compile(r"[0-9a-f]{32}")
_NAMESPACE: Final = re.compile(rf"{_STEP}(?:\|{_STEP})*")
_RECORD: Final = re.compile(_UUID)


def _fields(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _written(form: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and form.fullmatch(value) is not None


def server_ids(payload: object) -> frozenset[str]:
    """Graph interrupts and namespaces, a team's message and a room's result.

    Anything else, even in the same form, is what a person or a model sent.
    """
    delivery = _fields(payload)
    respond = _fields(delivery.get("respond"))
    answers = [respond, *map(_fields, _items(respond.get("responses")))]
    team = _fields(delivery.get("team_reply_resume"))
    interrupts = [
        *_items(delivery.get("interruptIds")),
        delivery.get("interrupt"),
        team.get("interrupt"),
        *(answer.get("interrupt_id") for answer in answers),
    ]
    records = [team.get("message")]
    if delivery.get("type") == "room_peer_reply":
        records.append(delivery.get("result_id"))
    found = {item for item in interrupts if _written(_INTERRUPT, item)}
    found.update(item for item in records if _written(_RECORD, item))
    for answer in answers:
        steps = _items(answer.get("namespace"))
        if all(isinstance(step, str) for step in steps) and _written(_NAMESPACE, "|".join(steps)):
            found.update(steps)
    return frozenset(found)
