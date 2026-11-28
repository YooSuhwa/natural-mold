"""Secret rejection must survive a fork from the pre-model input checkpoint."""

from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.guardrails.checkpoint_input import protect_checkpoint_input
from app.guardrails.history import BLOCKED_INPUT_TEXT
from app.guardrails.middleware import Guard
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_guardrail_events import KR_DEFAULT, _conversation, _rows
from tests.test_guardrail_middleware import SECRET, _model, _text


async def test_input_fork_stays_masked_and_refuses_before_model(db: AsyncSession) -> None:
    conversation, agent_id = await _conversation(db)
    org = unit_context(TEST_USER_ID)
    cfg = AgentConfig(
        "openai",
        "unit",
        None,
        None,
        "Test",
        [],
        str(conversation),
        org_context=org,
        agent_id=str(agent_id),
        user_id=str(TEST_USER_ID),
        guardrail_resolved=True,
        guardrail_rules=KR_DEFAULT,
    )
    guard = Guard(KR_DEFAULT, org.tenant_id)
    model = _model(AIMessage(content="Received."))
    saver = InMemorySaver()
    agent = build_agent(model, [], "Test", checkpointer=saver, guard=guard)
    config: RunnableConfig = {"configurable": {"thread_id": str(conversation)}}
    payload = {
        "messages": [{"id": "human-1", "role": "user", "content": f"Test credential {SECRET}"}]
    }
    safe = await protect_checkpoint_input(cfg, payload, str(uuid4()))
    await agent.ainvoke(safe, config)
    assert not model.seen
    states = [state async for state in agent.aget_state_history(config)]
    assert all(SECRET not in str(state.values) for state in states)
    before = next(
        state for state in states if state.next and len(state.values.get("messages", [])) == 1
    )
    saved_human = before.values["messages"][0]
    assert saved_human.id == "human-1"
    assert saved_human.content == "Test credential [비밀값]"

    replayed = await agent.ainvoke(None, before.config)
    assert "가드레일 정책(secrets)" in replayed["messages"][-1].content
    assert not model.seen
    await agent.ainvoke({"messages": [HumanMessage(content="Hello")]}, config)
    assert len(model.seen) == 1
    assert BLOCKED_INPUT_TEXT in _text(model.seen[0])
    assert SECRET not in _text(model.seen[0])
    assert [row.action for row in await _rows() if row.conversation_id == conversation] == ["block"]
