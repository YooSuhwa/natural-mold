"""A company's model choice reads the question only after the start was allowed."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import runtime
from app.llm_gateway.routing import SETTING, RoutingPolicy
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.organization import Tenant
from app.services import conversation_run_queue_service as queue
from app.services import conversation_run_queue_worker as worker
from tests.authz.execution_gateway_testkit import seed_graph
from tests.authz.f05_support import enforce
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.authz.test_private_queue_worker_read_order import private_selects
from tests.legacy_chat_fixture import opt_out_of_chat_gate


@pytest.mark.parametrize("allowed", [True, False])
async def test_the_question_is_read_after_the_start_was_allowed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, allowed: bool
) -> None:
    graph = await seed_graph(db, conversations=1)
    context, agent_id, [conversation_id] = graph.context, graph.agent_id, graph.conversation_ids
    light = Model(provider="openai", model_name="light", display_name="L", context_window=200_000)
    db.add(light)
    await db.execute(opt_out_of_chat_gate(context.tenant_id))
    await db.execute(update(Conversation).values(source="ui"))
    await db.flush()
    tenant = await db.get_one(Tenant, context.tenant_id, populate_existing=True)
    policy = RoutingPolicy(mode="on", light_model_id=light.id)
    tenant.settings = {**(tenant.settings or {}), SETTING: policy.model_dump(mode="json")}
    await db.commit()
    grant = (f"user:{context.user_id}", "can_run", f"agent:{agent_id}")
    monkeypatch.setattr(runtime, "_current", enforce(grant))
    queued = await queue.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=context,
        client_request_id="choice",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "안녕"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    claimed = await queue.claim_next_input(db, conversation_id=conversation_id, context=context)
    assert claimed is not None
    light_id, run_id = light.id, claimed.run.id
    await db.commit()
    prepare, start = AsyncMock(), AsyncMock()
    monkeypatch.setattr(worker, "resolve_agent_context", prepare)
    monkeypatch.setattr(worker, "start_conversation_run", start)
    if not allowed:
        monkeypatch.setattr(runtime, "_current", enforce())
    with queue_resource_sql(db) as statements:
        await worker.launch_claimed_input(queued.id)
    run = await db.get_one(ConversationRun, run_id, populate_existing=True)
    if allowed:
        start.assert_awaited_once()
        assert prepare.await_args is not None
        assert prepare.await_args.kwargs["routed_model_id"] == light_id
        assert run.routed_model_id == light_id
    else:
        prepare.assert_not_called()
        assert private_selects(statements) == []
        assert run.model_routing is None
