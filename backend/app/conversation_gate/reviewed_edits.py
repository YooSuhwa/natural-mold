"""Arguments a reviewer changed: refused when private, otherwise delivered as they were typed."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any, Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, current_web_ingress_policy
from app.guardrails.detectors import number_text
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_DEPTH

_LABEL: Final = re.compile(r"\[[^\[\]]{1,20}\]")


def _decisions(response: Any) -> list[Any]:
    found = response.get("decisions") if isinstance(response, dict) else None
    return found if isinstance(found, list) else []


def _edited(decision: Any) -> Any:
    if not isinstance(decision, dict) or decision.get("type") != "edit":
        return None
    action = decision.get("edited_action")
    return action.get("args") if isinstance(action, dict) else None


def reviewed_arguments(payload: object) -> frozenset[int]:
    """The argument objects of an answer's edits, which ``refuse_private_edits`` has read."""
    delivery = payload if isinstance(payload, dict) else {}
    respond = delivery.get("respond")
    answers = [respond]
    if isinstance(respond, dict) and isinstance(respond.get("responses"), list):
        answers.extend(respond["responses"])
    responses = [answer.get("response") for answer in answers if isinstance(answer, dict)]
    if isinstance(card := delivery.get("response"), dict):
        responses.extend(card.values())
    arguments = (_edited(decision) for item in responses for decision in _decisions(item))
    return frozenset(id(args) for args in arguments if isinstance(args, dict))


def _texts(value: Any, depth: int = 0) -> Iterator[str]:
    if depth > MAX_QUEUE_INPUT_DEPTH:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    if isinstance(value, str):
        yield value
    elif isinstance(value, int | float) and not isinstance(value, bool):
        yield number_text(value)
    elif isinstance(value, dict):
        for name, item in value.items():
            yield str(name)
            yield from _texts(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item, depth + 1)


def _hidden(text: str, safe: str) -> list[str]:
    """What the check replaced in ``text``, read from the parts it kept."""
    kept = "(.+?)".join(re.escape(part) for part in _LABEL.split(safe))
    found = re.fullmatch(kept, text, re.DOTALL)
    return [part for part in found.groups() if not _LABEL.fullmatch(part)] if found else [text]


async def _adds_private_data(policy: GatePolicy, args: dict[str, Any], shown: Any) -> bool:
    from app.conversation_gate.ingress import inspect_text

    known = list(_texts(shown))
    for text in _texts(args):
        if text in known:
            continue
        try:
            safe = await inspect_text(policy, text)
        except GateRejected as exc:
            if exc.reason is not GateReason.POLICY_BLOCKED:
                raise
            return True
        if safe != text and any(
            all(part not in seen for seen in known) for part in _hidden(text, safe)
        ):
            return True
    return False


async def refuse_private_edits(
    db: AsyncSession, tenant_id: UUID, answers: Iterable[tuple[Any, Any]]
) -> None:
    """Refuse before anything is recorded: the run keeps an edit where the company hides it.

    ``answers`` pairs each response with the interrupt it answers. A value the card already
    showed is in the run as it is, so keeping it adds nothing.
    """
    edits = []
    for response, pending in answers:
        asked = pending.get("action_requests") if isinstance(pending, dict) else None
        for index, decision in enumerate(_decisions(response)):
            if isinstance(args := _edited(decision), dict):
                call = asked[index] if isinstance(asked, list) and index < len(asked) else None
                edits.append((args, call.get("args") if isinstance(call, dict) else None))
    if not edits:
        return
    policy = await current_web_ingress_policy(db, tenant_id)
    if policy.mode == "off":
        return
    for args, shown in edits:
        if await _adds_private_data(policy, args, shown):
            raise GateRejected(GateReason.PRIVATE_EDIT)
