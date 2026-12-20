from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.feature_settings import MOLDY_MAIN, with_feature
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyContext
from app.models.organization import Organization
from app.models.skill import AgentSkillLink, Skill
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import (
    _body,
    _endpoint,
    _remote_predecessor,
)
from tests.test_ag_ui_command_http import (
    detached_reader as detached_reader,
)
from tests.test_moldy_links import URL, decide, install_memo
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured
from tests.test_returned_turns import config

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions", "detached_reader")
MAIL = "sample@example.invalid"
CTX = unit_context(TEST_USER_ID)


async def effects(db):
    return [
        await db.scalar(select(func.count()).select_from(model))
        for model in (ConversationRun, ConversationRunInput, SpendEvent, TokenUsage)
    ]


async def send(db, client, main_run, monkeypatch, tmp_path, mode, *, agent=None):
    sid, item = await install_memo(db, client, monkeypatch, tmp_path)
    cid = UUID(main_run["conversation_id"])
    review = {
        "conversation_id": str(cid),
        "main": main_run["main"],
        "kind": "skill",
        "request_id": str(uuid4()),
        "revision": item["revision"],
        "target_id": sid,
        "operation": "review",
    }
    confirm = await client.post(URL, json=await decide(client, review))
    assert confirm.status_code == 200
    await config(db, mode)
    prior = await _remote_predecessor(db, cid)
    command = _body(cid)
    opts = {
        "main": main_run["main"],
        "resourceContext": {"resources": [{"kind": "skill", "id": sid, "label": "memo"}]},
    }
    command["forwardedProps"] = {"moldy": opts}
    command["runId"] = "moldy-" + "bcdf" * 8
    msg = command["messages"][0]
    msg["id"] = command["runId"]
    msg["content"] = "Review text " + MAIL
    if agent:
        search = await client.post(
            "/api/moldy/candidates/search",
            json={"trigger": "@", "kinds": ["agent"], "query": agent.name},
        )
        assert search.status_code == 200
        selected = next(item for item in search.json()["items"] if item["id"] == str(agent.id))
        opts["composerRefs"] = {
            "version": 1,
            "bindings": [
                {
                    "key": "a",
                    "kind": "agent",
                    "id": selected["id"],
                    "revision": selected["revision"],
                }
            ],
            "segments": [{"ref": "a", "display": "@" + selected["label"]}, {"text": " 자료 확인"}],
        }
        msg["content"] = "@" + selected["label"] + " 자료 확인"
    resp = await client.post(_endpoint(cid), json=command)
    assert resp.status_code == 200, resp.status_code
    row = (
        await db.scalars(
            select(ConversationRunInput).filter_by(conversation_id=cid, status="pending")
        )
    ).one()
    assert sid in str(row.input_payload)
    if mode == "mask":
        assert MAIL not in str(row.input_payload)
    return cid, prior, row, sid


async def invalidate(db, change, sid):
    if change == "unlink":
        await db.delete(
            (await db.scalars(select(AgentSkillLink).filter_by(skill_id=UUID(sid)))).one()
        )
    elif change == "revision":
        skill = await db.get_one(Skill, UUID(sid))
        skill.description = "Updated description"
    elif change == "expiry":
        from datetime import UTC, datetime, timedelta

        from app.models.skill_intake import SkillInspection, SkillInstallation

        installation = (
            await db.scalars(select(SkillInstallation).filter_by(skill_id=UUID(sid)))
        ).one()
        item = await db.get_one(SkillInspection, installation.inspection_id)
        item.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    elif change == "off":
        org = await db.get_one(Organization, TEST_ORG_ID)
        org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    elif change == "context":
        target = (await db.scalars(select(MoldyContext).filter_by(active=True))).one()
        target.context_revision += 1
    elif change == "branch":
        from app.models.conversation import Conversation

        target = (await db.scalars(select(MoldyContext).filter_by(active=True))).one()
        conversation = await db.get_one(Conversation, target.execution_conversation_id)
        conversation.active_branch_checkpoint_id = str(uuid4())
    elif change == "expired_context":
        target = (await db.scalars(select(MoldyContext).filter_by(active=True))).one()
        target.active = False
    await db.commit()


@pytest.mark.parametrize("mode", ["mask", "off"])
@pytest.mark.parametrize(
    "change",
    ["valid", "unlink", "revision", "expiry", "off", "context", "branch", "expired_context"],
)
async def test_claimed_skill_before_start(
    db, client, main_run, monkeypatch, tmp_path, mode, change
):
    from unittest.mock import AsyncMock

    from app.services import conversation_run_queue_worker as worker
    from app.services.conversation_run_queue_claim import claim_next_input
    from app.services.conversation_run_queue_launch import launch_claimed_input_here

    cid, prior, row, sid = await send(db, client, main_run, monkeypatch, tmp_path, mode)
    await transition_run(db, prior, "completed")
    await db.commit()
    claimed = await claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed is not None and claimed.input.id == row.id
    await db.commit()
    started = AsyncMock()
    monkeypatch.setattr(worker, "start_conversation_run", started)
    await invalidate(db, change, sid)
    before = await effects(db)
    rid = claimed.run.id
    await launch_claimed_input_here(row.id, expected_run_id=rid)
    if change == "valid":
        started.assert_awaited_once()
        assert started.await_args is not None
        assert started.await_args.kwargs["run_id"] == rid
        assert await effects(db) == before
        return
    await db.refresh(row)
    await db.refresh(claimed.run)
    assert row.status == "failed" and claimed.run.status == "failed"
    assert claimed.run.error_code in {
        "queue_resource_context_unavailable",
        "queue_rehydrate_failed",
        "authority_revoked",
    }
    await launch_claimed_input_here(row.id, expected_run_id=rid)
    started.assert_not_awaited()
    assert before == await effects(db)
    assert not claimed.run.is_active
    assert not any(before[2:])


@pytest.mark.parametrize("mode", ["mask", "off"])
@pytest.mark.parametrize("resume", [False, True])
async def test_skill_reference_does_not_hide_a_withdrawn_agent(
    db, client, main_run, monkeypatch, tmp_path, configured, mode, resume
):
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from langchain_core.messages import HumanMessage

    from app.agent_runtime.moldy_budget import MainHistory
    from app.chat_recovery.fence import ExecutionPermissionChanged, claim_run_owner, run_fence_scope
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.conversation_run_queue_claim import claim_next_input
    from tests.agent_runtime.test_moldy_budget import prompt
    from tests.conftest import make_agent

    target = await make_agent(db, model_id=configured, name="리서처")
    await db.commit()
    cid, prior, row, _ = await send(db, client, main_run, monkeypatch, tmp_path, mode, agent=target)
    await transition_run(db, prior, "completed")
    await db.commit()
    claimed = await claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed and claimed.input.id == row.id
    worker = "moldy-eg-e-combined"
    run = claimed.run
    await transition_run(db, run, "running", worker_instance_id=worker)
    fence = claim_run_owner(run, worker)
    await db.commit()
    question = prompt([HumanMessage(content="@리서처 자료 확인", id=str(row.id))])
    handler = AsyncMock()
    with run_fence_scope(fence):
        await MainHistory().awrap_model_call(question, handler)
    assert handler.await_args and "@리서처" in str(handler.await_args.args[0].messages)
    if resume:
        assert prior.agent_id is not None
        await transition_run(db, run, "interrupted", interrupt_id="review")
        await db.commit()
        accepted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=cid,
                root_agent_id=prior.agent_id,
                context=CTX,
                source="chat",
                run_source="resume",
                parent_run_id=run.id,
                interrupt_id="review",
                input_preview=None,
            ),
        )
        run = await db.get_one(ConversationRun, accepted.run_id)
        await transition_run(db, run, "running", worker_instance_id=worker)
        fence = claim_run_owner(run, worker)
        await db.commit()
    assert run.metadata_json and run.metadata_json["moldy_selection_input"] == str(row.id)
    target.archived_at = datetime.now(UTC)
    await db.commit()
    before = await effects(db)
    with run_fence_scope(fence), pytest.raises(ExecutionPermissionChanged):
        await MainHistory().awrap_model_call(question, handler)
    handler.assert_awaited_once()
    assert await effects(db) == before
