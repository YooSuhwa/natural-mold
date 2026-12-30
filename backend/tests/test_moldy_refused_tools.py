"""A main run refuses a tool it cannot use at once, and a stopped branch can still go on."""

from dataclasses import dataclass, field, replace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.moldy_draft_tool import tool as draft_tool
from app.agent_runtime.moldy_platform import proposal_tool
from app.agent_runtime.moldy_platform import tool as platform_tool
from app.agent_runtime.moldy_refused_calls import NO_DRAFT, NO_PROPOSAL, RESULT_TURN
from app.agent_runtime.runtime.connection_guard_policy import CredentialState
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tools.ask_user import ask_user
from app.approvals.moldy_access import DRAFT
from app.async_tasks.results import deliver_result
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.models.conversation_run import ConversationRun
from app.schemas.moldy import MainContext
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.moldy_context import pin_main_read, resolve_main_target
from tests.authz.f07_support import ME, Ledger, guard, guarded, interrupts, plain_tool
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_gate_model import _config, _RecordingModel
from tests.test_moldy_returns import ended as ended
from tests.test_moldy_same_requests import CTX
from tests.test_moldy_same_requests import branch as branch
from tests.test_moldy_same_requests import branches as branches
from tests.test_moldy_same_requests import chat as chat
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

APPROVE = {"allowed_decisions": ["approve", "reject"]}
READ = ("moldy_platform_read", {"kind": "skill"})
SAVE = (DRAFT, {"text": "원문"})


@dataclass
class Turn:
    """One answer of the model in a main run whose tools can stop at every kind of card."""

    fence: RunFence
    question: str
    guarded: bool = True
    ledger: Ledger = field(default_factory=Ledger)

    async def answers(self, *calls: tuple[str, dict]) -> tuple[dict[str, ToolMessage], list]:
        """The results by tool, and the cards that stopped the run."""
        names = ("send_mail", "post_message", "execute_in_skill")
        model = _RecordingModel(
            profile={"max_input_tokens": 128_000},
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[{"name": n, "id": f"call-{n}", "args": a} for n, a in calls],
                ),
                AIMessage(content="끝"),
            ],
        )
        self.ledger.states["mail"] = CredentialState("missing", ME, "api_key")
        with run_fence_scope(self.fence):
            graph = build_agent(
                model,
                [
                    platform_tool(AsyncMock()),
                    proposal_tool(AsyncMock()),
                    draft_tool(),
                    ask_user,
                    *(plain_tool(self.ledger, name) for name in names),
                ],
                "System",
                interrupt_on={DRAFT: APPROVE, "post_message": APPROVE},
                middleware=[guard(self.ledger, guarded={"send_mail": guarded("send_mail", "mail")})]
                if self.guarded
                else [],
                checkpointer=InMemorySaver(),
            )
            asked = [HumanMessage(id=self.question, content="질문")]
            result = await graph.ainvoke({"messages": asked}, _config(), durability="sync")
        cards = interrupts(result)
        assert cards or isinstance(result["messages"][-1], AIMessage)
        return {
            m.name: m for m in result["messages"] if isinstance(m, ToolMessage) and m.name
        }, cards


@pytest.fixture
async def notice(db, ended, concurrent_sqlite_sessions) -> RunFence:
    assert await deliver_result(db, ended, CTX)
    await db.commit()
    claimed = await claim_next_input(db, conversation_id=ended.parent_conversation_id, context=CTX)
    assert claimed
    await transition_run(db, claimed.run, "running", worker_instance_id="refused-tools")
    fence = claim_run_owner(claimed.run, "refused-tools")
    fence = replace(fence, skill_policy_mode="enforce")
    await db.commit()
    assert fence.main_view == claimed.run.agent_id
    return fence


@pytest.mark.parametrize(
    "calls",
    [
        [SAVE],
        [("write_file", {"file_path": "/a.md", "content": "원문"})],
        [READ],
        [("task", {"description": "조사", "subagent_type": "general-purpose"})],
        [("ask_user", {"question": "어느 분기인가요?"})],
        [("send_mail", {"q": "연결이 끊긴 도구"})],
        [("execute_in_skill", {"q": "스킬"})],
        [READ, SAVE, ("send_mail", {"q": "메일"}), ("execute_in_skill", {"q": "스킬"})],
    ],
    ids=lambda calls: "+".join(name for name, _ in calls),
)
@pytest.mark.parametrize("connected", ["guarded", "plain"])
async def test_a_result_notice_refuses_every_tool_before_any_card(notice, calls, connected):
    turn = Turn(notice, "result", guarded=connected == "guarded")
    answers, cards = await turn.answers(*calls)
    assert not cards and not turn.ledger.ran
    assert {name: (m.status, m.content) for name, m in answers.items()} == {
        name: ("error", RESULT_TURN) for name, _ in calls
    }


branches_only = pytest.mark.parametrize("branch", ["edit", "regenerate"], indirect=True)


@branches_only
async def test_a_branch_refuses_a_draft_without_an_approval_card(branch):
    _, fence, history = branch
    answers, cards = await Turn(fence, history.value[-1].id).answers(SAVE)
    assert not cards
    assert (answers[DRAFT].status, answers[DRAFT].content) == ("error", NO_DRAFT)


@branches_only
@pytest.mark.parametrize("connected", ["guarded", "plain"])
async def test_calls_a_branch_can_make_still_ask_beside_a_refused_one(branch, connected):
    _, fence, history = branch
    turn = Turn(fence, history.value[-1].id, guarded=connected == "guarded")
    answers, cards = await turn.answers(SAVE, ("post_message", {"q": "공지"}))
    assert [[a["name"] for a in card["action_requests"]] for card in cards] == [["post_message"]]
    assert answers[DRAFT].content == NO_DRAFT and not turn.ledger.ran


@branches_only
async def test_a_connection_is_still_asked_for_beside_a_refused_call(branch):
    _, fence, history = branch
    turn = Turn(fence, history.value[-1].id)
    answers, cards = await turn.answers(SAVE, ("send_mail", {"q": "메일"}))
    assert [card["items"][0]["tool_names"] for card in cards] == [["send_mail"]]
    assert answers[DRAFT].content == NO_DRAFT and not turn.ledger.ran


@branches_only
async def test_a_branch_refuses_a_proposal(branch):
    _, fence, history = branch
    proposal = ("moldy_propose_work", {"kind": "self"})
    answers, cards = await Turn(fence, history.value[-1].id).answers(proposal)
    assert not cards and answers["moldy_propose_work"].content == NO_PROPOSAL


@pytest.mark.parametrize("branch", ["edit", "regenerate"], indirect=True)
async def test_a_branch_that_became_the_current_one_can_be_resumed(chat, branches, branch):
    run, _, history = branch
    await branches.settle(run, history)
    resume = ConversationRun(
        source="resume",
        conversation_id=run.conversation_id,
        parent_run_id=run.id,
        agent_id=run.agent_id,
    )
    await pin_main_read(chat.db, CTX, resume)
    assert resume.metadata_json
    marker = MainContext.model_validate(resume.metadata_json["moldy_platform_read"])
    assert await resolve_main_target(chat.db, CTX, run.conversation_id, marker)
