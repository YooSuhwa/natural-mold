"""The approval cards a resumed run answers: which calls each showed, in which order.

A resume builds the agent again from the settings of now, and the approval step pairs the
answers with whatever it would ask *now*. When a setting changed while the card waited, an
answer then reached another call, a rejected call ran, or the counts differed and the run
failed. So a resumed run reads its cards from the checkpoint, and the approval step that
stopped asks for exactly those calls again. A call that must be asked about only since then
was never shown to anybody: it is refused, and the model may call it again (which asks).

A linked child agent stops in a checkpoint of its own (``tools:<task id>``), and the root
only repeats its card. Each card is therefore known by the full namespace of the step that
stopped, which LangGraph gives to the same step again when the run resumes.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Final

from langgraph.checkpoint.serde.types import INTERRUPT
from langgraph.config import get_config
from langgraph.types import Interrupt

from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.approvals.call_matching import matching_positions
from app.approvals.step_names import APPROVAL_NAME, HITL_SLOT
from app.authz.org_context import OrgContext

_TASK_NODE: Final = "tools"
_AGENT_NAME: Final = "lc_agent_name"
CHANGED: Final = (
    "이 도구 호출은 실행되지 않았습니다. 승인을 기다리는 동안 이 도구도 승인을 받도록 "
    "설정이 바뀌었습니다. 필요하면 같은 호출을 다시 요청하세요. 그러면 사용자에게 승인을 "
    "요청합니다."
)


@dataclass(frozen=True, slots=True)
class AskedCard:
    """One paused approval step (``name``, at ``namespace``) and the calls its card showed.

    ``agent`` is the name of the child agent that stopped; ``None`` for the root's card.
    """

    namespace: str
    name: str
    calls: tuple[tuple[str, Any], ...]
    allowed: tuple[tuple[str, ...], ...]
    agent: str | None = None
    resource_keys: Mapping[str, str] = field(default_factory=dict, compare=False, repr=False)

    @property
    def root(self) -> bool:
        return "|" not in self.namespace

    def match(self, tool_calls: Sequence[Mapping[str, Any]]) -> dict[str, tuple[str, ...]] | None:
        """The shown calls among ``tool_calls`` by id, with the decisions the card offered.

        ``None`` when the message is not the one the card showed.
        """
        if not self.calls or len(self.allowed) != len(self.calls):
            return None
        ids: list[str] = []
        seen: set[str] = set()
        for call in tool_calls:
            call_id = call.get("id")
            if not isinstance(call_id, str) or not call_id.strip() or call_id in seen:
                return None
            ids.append(call_id)
            seen.add(call_id)
        positions = matching_positions(self.calls, tool_calls)
        if positions is None:
            return None
        return {ids[pos]: allowed for pos, allowed in zip(positions, self.allowed, strict=True)}


_cards: ContextVar[tuple[AskedCard, ...]] = ContextVar("asked_approval_cards", default=())


def asked_cards() -> tuple[AskedCard, ...]:
    return _cards.get()


def card_here() -> AskedCard | None:
    """The card the graph node running now stopped on, if it is one of the run's cards."""
    cards = _cards.get()
    if not cards:
        return None
    here = (get_config().get("configurable") or {}).get("checkpoint_ns")
    return next((card for card in cards if card.namespace == here), None)


@contextmanager
def asked_cards_scope(cards: Sequence[AskedCard]) -> Iterator[None]:
    token = _cards.set(tuple(cards))
    try:
        yield
    finally:
        _cards.reset(token)


def _card_of(
    parent: str, task_id: str, interrupt: Any, agent: str | None = None
) -> AskedCard | None:
    value = getattr(interrupt, "value", None)
    if not isinstance(value, Mapping):
        return None
    actions, configs = value.get("action_requests"), value.get("review_configs")
    if not isinstance(actions, list) or not isinstance(configs, list) or not actions:
        return None
    for name in (HITL_SLOT, APPROVAL_NAME):
        namespace = _under(parent, f"{name}.after_model:{task_id}")
        if Interrupt.from_ns(None, namespace).id == interrupt.id:
            return AskedCard(
                namespace,
                name,
                tuple((a["name"], a["args"]) for a in actions),
                tuple(tuple(c["allowed_decisions"]) for c in configs),
                agent,
                resource_keys={
                    call_id: key
                    for action, review in zip(actions, configs, strict=False)
                    if isinstance(call_id := action.get("tool_call_id"), str)
                    and review.get("action_name") == action["name"]
                    and isinstance(target := review.get("approval_target"), Mapping)
                    and target.get("definition_fingerprint")
                    and isinstance(key := target.get("resource_key"), str)
                },
            )
    return None


def _under(parent: str, step: str) -> str:
    return f"{parent}|{step}" if parent else step


async def _cards_in(
    saver: Any, where: dict[str, Any], saved: Any, agent: str | None
) -> list[AskedCard]:
    parent = where["checkpoint_ns"]
    found: list[AskedCard] = []
    for task_id, channel, value in saved.pending_writes or []:
        if channel != INTERRUPT:
            continue
        cards = [_card_of(parent, task_id, interrupt, agent) for interrupt in value]
        found += [card for card in cards if card is not None]
        if all(cards):
            continue
        below = {
            "thread_id": where["thread_id"],
            "checkpoint_ns": _under(parent, f"{_TASK_NODE}:{task_id}"),
        }
        child = await saver.aget_tuple({"configurable": below})
        if child is not None:
            found += await _cards_in(saver, below, child, (child.metadata or {}).get(_AGENT_NAME))
    return found


async def load_asked_cards(
    db: Any, thread_id: str, context: OrgContext, checkpoint_id: str | None = None
) -> tuple[AskedCard, ...]:
    """The cards of the approval steps the thread waits on, its child agents' included."""
    try:
        saver = await conversation_checkpointer(thread_id, context, db=db, goes_on=True)
    except RuntimeError:
        return ()
    where = {"thread_id": thread_id, "checkpoint_ns": ""}
    at = {**where, "checkpoint_id": checkpoint_id} if checkpoint_id else where
    saved = await saver.aget_tuple({"configurable": at})
    return tuple(await _cards_in(saver, where, saved, None)) if saved else ()


__all__ = [
    "CHANGED",
    "AskedCard",
    "asked_cards",
    "asked_cards_scope",
    "card_here",
    "load_asked_cards",
]
