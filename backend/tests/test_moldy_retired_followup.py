"""A readable follow-up question must survive revocation of the answer's source."""

from typing import cast
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import ChannelVersions, CheckpointMetadata, empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event

from app.models.conversation_run import ConversationRun
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.returned_turns import returned_turns
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY
from tests.moldy_handover_support import (
    begin_work,
    check_costs,
    finish,
    pressure,
    rotate,
    running,
    summarize_once,
    transmit,
    unlink,
)
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_analytics_inputs import effects
from tests.test_moldy_sessions import configured as configured
from tests.test_moldy_summary_accounting import initial as initial
from tests.test_moldy_summary_accounting import main_run as main_run
from tests.test_returned_turns import config


@pytest.mark.parametrize("main_run", [True], indirect=True)
@pytest.mark.parametrize(
    "rid",
    [UUID("bacacaaa-bdbd-4ded-bcde-cdebdadaadaf"), UUID("a04356d7-1e6c-412d-8722-17907450d6f4")],
    ids=["ordinary", "numeric"],
)
async def test_masked_followup_after_handover(db, client, main_run, configured, monkeypatch, rid):
    job, child, _ = await begin_work(db, client, main_run, monkeypatch)
    await pressure(db, job)
    await finish(db, child, configured)
    _, row, _ = await transmit(db, client, job, child)
    summary = await summarize_once(db, client, job, row, configured)
    question = "후속 질문을 남깁니다"
    answer = "도서 열람판 회신 표본"
    cid = job.parent_conversation_id

    def choose(_, __, run):
        run.id = rid

    event.listen(ConversationRun, "before_insert", choose)
    try:
        accepted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=cid,
                root_agent_id=job.parent_agent_id,
                context=OWNER,
                source="chat",
                input_preview=question,
            ),
        )
    finally:
        event.remove(ConversationRun, "before_insert", choose)
    assert accepted.run_id == rid
    follow = await db.get_one(ConversationRun, rid)
    assert str(summary.id) in (follow.metadata_json or {})["moldy_return_sources"]
    await running(db, follow)
    await transition_run(db, follow, "completed")
    await db.commit()
    store = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: store)
    saved = empty_checkpoint()
    version: ChannelVersions = {"messages": 2}
    saved["channel_values"] = {
        "messages": [
            HumanMessage(content=question, id="question-a"),
            AIMessage(content=answer, id="answer-a"),
        ]
    }
    saved["channel_versions"] = version
    await store.aput(
        {"configurable": {"thread_id": str(cid), "checkpoint_ns": ""}},
        saved,
        cast(
            CheckpointMetadata,
            {"moldy_run_id": str(rid), CHECKPOINT_TENANT_KEY: str(OWNER.tenant_id)},
        ),
        version,
    )
    current = await rotate(db, client, main_run)
    await config(db, "mask")
    url = "/api/moldy/history"
    query = {**current, "kind": "timeline", "query": ""}
    previous = await effects(db)
    visible = await client.post(url, json=query)
    assert visible.status_code == 200 and answer in visible.text and question in visible.text, (
        visible.text
    )
    await unlink(db, job)
    scope = await returned_turns(db, OWNER, cid)
    assert rid in scope.denied and rid in scope.questions
    redacted = await client.post(url, json=query)
    assert answer not in redacted.text and str(summary.id) not in redacted.text
    assert await effects(db) == previous
    await check_costs(client, job, 34)
    assert redacted.status_code == 200 and question in redacted.text, redacted.text
