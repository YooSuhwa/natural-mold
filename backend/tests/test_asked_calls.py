"""A resumed run asks for the calls its approval cards showed, the root's and its children's."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest
from deepagents import create_deep_agent
from langchain.agents import create_agent
from langchain.agents.middleware.human_in_the_loop import InterruptOnConfig
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.runtime.connection_guard_order import (
    GuardedApprovalMiddleware,
    ProtectedApprovalMiddleware,
    hold_asked_child,
)
from app.approvals import asked_calls
from app.approvals.asked_calls import CHANGED, asked_cards_scope, load_asked_cards
from app.approvals.step_names import APPROVAL_NODE, APPROVAL_NODES, HITL_NODE
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID

RULE: InterruptOnConfig = {"allowed_decisions": ["approve", "reject"]}
APPROVE, REJECT = {"type": "approve"}, {"type": "reject", "message": "no"}
RAN: list[str] = []
RECIPIENTS: list[str] = []


@tool
def send_mail(to: str) -> str:
    """Send."""
    RAN.append("send_mail")
    RECIPIENTS.append(to)
    return "sent"


@tool
def search_mail(q: str) -> str:
    """Search."""
    RAN.append("search_mail")
    return "found"


class Model(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Model:
        return self


@pytest.fixture
def saver(monkeypatch: pytest.MonkeyPatch) -> InMemorySaver:
    RAN.clear()
    RECIPIENTS.clear()
    memory = InMemorySaver()

    async def opened(*_args: Any, **_kwargs: Any) -> InMemorySaver:
        return memory

    monkeypatch.setattr(asked_calls, "conversation_checkpointer", opened)
    return memory


def ask(name: str, args: dict[str, Any], call_id: str) -> dict[str, Any]:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


def says(*calls: dict[str, Any]) -> AIMessage:
    return AIMessage("", tool_calls=list(calls))


def answers(out: Any, call_id: str) -> list[Any]:
    return [
        m.content
        for m in out["messages"]
        if isinstance(m, ToolMessage) and m.tool_call_id == call_id
    ]


SEARCH, SEND = ask("search_mail", {"q": "x"}, "c1"), ask("send_mail", {"to": "kim"}, "c2")
WHERE = {"configurable": {"thread_id": "t"}}


async def cards() -> tuple[asked_calls.AskedCard, ...]:
    return await load_asked_cards(None, "t", unit_context(TEST_USER_ID))


@pytest.mark.parametrize("step", [ProtectedApprovalMiddleware, GuardedApprovalMiddleware])
async def test_an_answer_reaches_only_the_call_its_card_showed(
    saver: InMemorySaver, step: type[ProtectedApprovalMiddleware]
) -> None:
    def agent(messages: Sequence[AIMessage], *asks: str) -> Any:
        rules: dict[str, bool | InterruptOnConfig] = dict.fromkeys(asks, RULE)
        return create_agent(
            Model(messages=iter(messages)),
            [send_mail, search_mail],
            checkpointer=saver,
            middleware=[step(interrupt_on=rules)],
        )

    await agent([says(SEARCH, SEND)], "send_mail").ainvoke(
        {"messages": [("user", "go")]}, WHERE, durability="sync"
    )
    [card] = await cards()
    assert (card.root, [name for name, _ in card.calls]) == (True, ["send_mail"])

    again = says(ask("search_mail", {"q": "x"}, "c3"))
    with asked_cards_scope([card]):
        out = await agent([again], "search_mail").ainvoke(
            Command(resume={"decisions": [APPROVE]}), WHERE, durability="sync"
        )
    assert RAN == ["send_mail"]
    assert answers(out, "c1") == [CHANGED]
    [asked] = out["__interrupt__"]
    assert [action["name"] for action in asked.value["action_requests"]] == ["search_mail"]
    await agent([AIMessage("done")], "search_mail").ainvoke(
        Command(resume={"decisions": [APPROVE]}), WHERE, durability="sync"
    )
    assert RAN == ["send_mail", "search_mail"]


@pytest.mark.parametrize(("decision", "ran"), [(APPROVE, ["send_mail"]), (REJECT, [])])
async def test_a_childs_card_is_held_though_nothing_asks_any_more(
    saver: InMemorySaver, decision: dict[str, Any], ran: list[str]
) -> None:
    def agent(of_root: Sequence[Any], of_child: Sequence[Any], *asks: str) -> Any:
        child = {
            "name": "mailer",
            "description": "sends mail",
            "system_prompt": "Mail.",
            "model": Model(messages=iter(of_child)),
            "tools": [send_mail, search_mail],
            "interrupt_on": dict.fromkeys(asks, RULE),
        }
        other = {**child, "name": "other", "interrupt_on": {}}
        children: Any = [hold_asked_child(child), hold_asked_child(other)]
        assert hold_asked_child(other) == other
        return create_deep_agent(
            model=Model(messages=iter(of_root)), tools=[], checkpointer=saver, subagents=children
        )

    task = ask("task", {"description": "mail", "subagent_type": "mailer"}, "t1")
    await agent([says(task)], [says(SEARCH, SEND)], "send_mail").ainvoke(
        {"messages": [("user", "go")]}, WHERE, durability="sync"
    )
    assert RAN == []
    [card] = await cards()
    assert (card.root, card.agent, [name for name, _ in card.calls]) == (
        False,
        "mailer",
        ["send_mail"],
    )

    with asked_cards_scope([card]):
        out = await agent([AIMessage("done")], [AIMessage("mailed")]).ainvoke(
            Command(resume={"decisions": [decision]}), WHERE, durability="sync"
        )
    assert "__interrupt__" not in out and answers(out, "t1") == ["mailed"]
    assert sorted(RAN) == sorted([*ran, "search_mail"])


async def test_a_thread_that_waits_for_nothing_has_no_card(saver: InMemorySaver) -> None:
    assert await cards() == ()


def test_the_step_names_are_the_nodes_langchain_makes() -> None:
    made = {
        step: next(
            name
            for name in create_agent(Model(messages=iter([])), [], middleware=[step({})]).nodes
            if name.endswith(".after_model")
        )
        for step in (ProtectedApprovalMiddleware, GuardedApprovalMiddleware)
    }
    assert made == {
        ProtectedApprovalMiddleware: HITL_NODE,
        GuardedApprovalMiddleware: APPROVAL_NODE,
    }
    assert set(made.values()) == APPROVAL_NODES


def _shown(*items: dict[str, Any]) -> asked_calls.AskedCard:
    return asked_calls.AskedCard(
        "here",
        HITL_NODE,
        tuple((item["name"], item["args"]) for item in items),
        (("approve", "edit", "reject"),) * len(items),
    )


def test_match_distinguishes_booleans_even_in_nested_arguments() -> None:
    first = ask("send_mail", {"targets": [{"visible": 1}]}, "number")
    second = ask("send_mail", {"targets": [{"visible": True}]}, "boolean")
    assert list(_shown(second).match([first, second]) or {}) == ["boolean"]
    assert _shown(first).match([second]) is None
    assert _shown(first).match([ask("send_mail", {"targets": [{"visible": 1.0}]}, "float")])


def test_a_masked_call_is_identified_by_visible_arguments_and_card_order() -> None:
    shown = ask("send_mail", {"to": "kim", "docs": ["<redacted>", 1]}, "hidden")
    calls = [
        ask("send_mail", {"to": "lee", "docs": ["first", 1]}, "other"),
        ask("send_mail", {"to": "kim", "docs": ["second", 1]}, "matched"),
        SEARCH,
        ask("send_mail", {"to": "kim", "docs": ["third", 1]}, "later"),
    ]
    assert list(_shown(shown, SEARCH).match(calls) or {}) == ["matched", SEARCH["id"]]
    assert list(_shown(SEARCH, shown).match(calls) or {}) == [SEARCH["id"], "later"]
    assert _shown(shown).match(calls) is None
    assert _shown(shown).match([calls[0]]) is None
    assert _shown(shown).match([ask("send_mail", {"to": "kim", "docs": ["a"]}, "x")]) is None


@pytest.mark.parametrize("step", [ProtectedApprovalMiddleware, GuardedApprovalMiddleware])
@pytest.mark.parametrize(
    "calls",
    [
        [SEND, {**SEND, "id": "other"}],
        [SEND, {**SEARCH, "id": SEND["id"]}],
        [{**SEND, "id": ""}],
        [{**SEND, "id": " "}],
        [{**SEND, "id": None}],
        [SEARCH],
        [],
    ],
)
def test_a_stale_card_never_uses_the_new_policy(
    monkeypatch: pytest.MonkeyPatch,
    step: type[ProtectedApprovalMiddleware],
    calls: list[dict[str, Any]],
) -> None:
    from app.agent_runtime.run_error_codes import protected_stream_error, run_error_code
    from app.agent_runtime.runtime import connection_guard_order
    from app.exceptions import ConflictError

    monkeypatch.setattr(connection_guard_order, "card_here", lambda: _shown(SEND))
    with pytest.raises(ConflictError) as failed:
        step(interrupt_on={}).after_model({"messages": [says(*calls)]}, None)
    assert (failed.value.status, failed.value.code) == (409, "STALE_INTERRUPT")
    assert run_error_code(failed.value, "unknown") == "STALE_INTERRUPT"
    assert run_error_code(protected_stream_error(failed.value), "unknown") == "STALE_INTERRUPT"


@pytest.mark.parametrize("step", [ProtectedApprovalMiddleware, GuardedApprovalMiddleware])
async def test_edit_after_policy_change_keeps_the_shown_call(
    saver: InMemorySaver, step: type[ProtectedApprovalMiddleware]
) -> None:
    def agent(messages: Sequence[AIMessage], ask_for: str) -> Any:
        return create_agent(
            Model(messages=iter(messages)),
            [send_mail, search_mail],
            checkpointer=saver,
            middleware=[step(interrupt_on={ask_for: True})],
        )

    await agent([says(SEARCH, SEND)], "send_mail").ainvoke(
        {"messages": [("user", "go")]}, WHERE, durability="sync"
    )
    [card] = await cards()
    decision = {"type": "edit", "edited_action": {"name": "send_mail", "args": {"to": "lee"}}}
    with asked_cards_scope([card]):
        out = await agent([AIMessage("done")], "search_mail").ainvoke(
            Command(resume={"decisions": [decision]}), WHERE, durability="sync"
        )
    assert RAN == ["send_mail"]
    assert answers(out, "c1") == [CHANGED]
    assert RECIPIENTS == ["lee"]
    proposal = next(m for m in out["messages"] if isinstance(m, AIMessage) and m.tool_calls)
    assert next(c for c in proposal.tool_calls if c["id"] == "c2")["args"] == {"to": "kim"}


@pytest.mark.parametrize("step", [ProtectedApprovalMiddleware, GuardedApprovalMiddleware])
@pytest.mark.parametrize(
    ("choice", "expected"),
    [("approve", [("kim", "draft")]), ("edit", [("kim", "edited")]), ("reject", [])],
    ids=["approve", "edit", "reject"],
)
async def test_a_masked_card_only_decides_the_matching_call_after_rules_change(
    saver: InMemorySaver,
    step: type[ProtectedApprovalMiddleware],
    choice: str,
    expected: list[tuple[str, str]],
) -> None:
    sent: list[tuple[str, str]] = []

    @tool
    def deliver(to: str, subject: str, options: list[dict[str, Any]]) -> str:
        """Deliver a message."""
        sent.append((to, subject))
        return f"sent {subject} to {to}"

    def delivery(to: str, flag: bool | int) -> dict[str, Any]:
        return ask("deliver", {"to": to, "subject": "draft", "options": [{"flag": flag}]}, to)

    def agent(message: AIMessage, rule: InterruptOnConfig | bool, search: bool) -> Any:
        return create_agent(
            Model(messages=iter([message])),
            [deliver, search_mail],
            checkpointer=saver,
            middleware=[step(interrupt_on={"deliver": rule, "search_mail": search})],
        )

    proposal = says(delivery("lee", 1), delivery("kim", True), SEARCH, delivery("park", True))
    original: InterruptOnConfig = {
        "allowed_decisions": ["approve", "edit", "reject"],
        "when": lambda request: request.tool_call["id"] == "kim",
    }
    await agent(proposal, original, True).ainvoke(
        {"messages": [("user", "go")]}, WHERE, durability="sync"
    )
    [card] = await cards()
    (name, args), search = card.calls
    assert args["to"] == "kim" and search[0] == "search_mail"
    masked = replace(card, calls=((name, {**args, "to": "<redacted>"}), search))
    decision: dict[str, Any] = {"type": choice}
    if choice == "edit":
        decision["edited_action"] = {"name": name, "args": {**args, "subject": "edited"}}
    with asked_cards_scope([masked]):
        out = await agent(AIMessage("done"), True, False).ainvoke(
            Command(resume={"decisions": [decision, REJECT]}), WHERE, durability="sync"
        )
    assert "__interrupt__" not in out and out["messages"][-1].content == "done"
    assert sent == expected and "search_mail" not in RAN
    assert answers(out, "lee") == [CHANGED] and answers(out, "park") == [CHANGED]
    [result] = [
        m for m in out["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "kim"
    ]
    if expected:
        assert (
            result.status == "success"
            and result.text.splitlines()[-1] == f"sent {expected[0][1]} to kim"
        )
    else:
        assert (
            result.status == "error"
            and result.additional_kwargs["lc_source"] == "hitl_interrupt_decision"
        )
