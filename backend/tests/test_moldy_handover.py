from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyContext, MoldyRequest
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import HOME, SESSIONS
from tests.test_moldy_sessions import configured as configured


def follow(main):
    return {
        "request_id": str(uuid4()),
        "mode": "main",
        "intent": "continue",
        "expected_generation": main["main"]["main_generation"],
        "previous": {"conversation_id": main["conversation_id"], "main": main["main"]},
    }


async def changed(db):
    run = (await db.scalars(select(ConversationRun))).one()
    run.metadata_json = {**run.metadata_json, "moldy_context_policy": "old"}
    await db.commit()


async def test_successor_keeps_address_and_replays_exactly_once(db, client, main_run, monkeypatch):
    monkeypatch.setattr("app.agent_runtime.checkpointer.delete_thread", AsyncMock())
    req = follow(main_run)
    assert (await client.get(HOME)).json().get("handover_required") is not True
    assert (await client.post(SESSIONS, json=req)).status_code == 409
    await changed(db)
    before = (await client.get(HOME)).json()
    assert before["handover_required"] is True
    assert not await db.scalar(select(MoldyContext).filter_by(active=False))
    result = await client.post(SESSIONS, json=req)
    assert result.status_code == 200, result.text
    nxt = result.json()
    old = main_run["conversation_id"]
    assert nxt["url"] == "/" and nxt["main_conversation_id"] == old
    assert nxt["execution_conversation_id"] != old
    assert nxt["context_revision"] == 2 and nxt["main_generation"] == 0
    assert (await client.post(SESSIONS, json=req)).json() == nxt
    assert (
        await client.post(SESSIONS, json={**req, "request_id": str(uuid4())})
    ).status_code == 409
    assert (await client.get(HOME)).json()["execution_conversation_id"] == nxt[
        "execution_conversation_id"
    ]
    assert (
        await db.scalars(select(MoldyContext.execution_conversation_id).filter_by(active=True))
    ).one() == UUID(nxt["execution_conversation_id"])
    assert (
        await db.scalars(select(MoldyContext.execution_conversation_id).filter_by(active=False))
    ).one() == UUID(old)
    assert (
        await client.delete("/api/conversations/" + nxt["execution_conversation_id"])
    ).status_code == 409
    assert (await client.delete("/api/conversations/" + old)).status_code in (200, 204)
    assert not await db.scalar(select(Conversation))
    assert not await db.scalar(select(MoldyContext))
    assert (await client.get(HOME)).json()["main_generation"] == 1


@pytest.mark.parametrize("state", ["pending", "running", "interrupted"])
async def test_handover_waits_for_queued_or_live_execution(db, client, main_run, state):
    await changed(db)
    req = follow(main_run)
    if state == "pending":
        row = (await db.scalars(select(ConversationRunInput))).one()
        row.status = "pending"
        row.run_id = None
    else:
        run = (await db.scalars(select(ConversationRun))).one()
        run.status = state
        run.is_active = True
    await db.commit()
    assert (await client.get(HOME)).json().get("handover_required") is not True
    assert (await client.post(SESSIONS, json=req)).status_code == 409
    assert await db.scalar(select(func.count()).select_from(MoldyContext)) == 1
    assert not await db.scalar(select(MoldyRequest).filter_by(request_id=UUID(req["request_id"])))


async def test_pressure_keeps_previous_until_confirmed_and_retention_skips_partial_group(
    db, client, main_run
):
    from app.agent_runtime.moldy_platform import Boundary
    from app.services.moldy_platform import read
    from app.services.retention.conversations import delete_conversation_row

    old = UUID(main_run["conversation_id"])
    run = (await db.scalars(select(ConversationRun))).one()
    run.status = "running"
    run.is_active = True
    await db.flush()
    for _ in range(2):
        await read(db, run, Boundary(0, (), overflow=True))
    run.status = "failed"
    run.is_active = False
    await db.commit()
    assert (await client.get(HOME)).json()["handover_required"]
    response = await client.post(SESSIONS, json=follow(main_run))
    assert response.status_code == 200, response.text
    new = UUID(response.json()["execution_conversation_id"])
    query = select(Conversation.id)
    assert await delete_conversation_row(db, old, query.where(Conversation.id != new)) is None
    assert await delete_conversation_row(db, new, query) is None
    assert set(await db.scalars(query)) == {old, new}
    from datetime import UTC, datetime, timedelta

    from app.models.execution_contract import ExecutionRequest

    assert await delete_conversation_row(db, old, query) is None
    assert set(await db.scalars(query)) == {old, new}
    contract = (await db.scalars(select(ExecutionRequest).filter_by(conversation_id=old))).one()
    contract.deadline = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    deleted = await delete_conversation_row(db, old, query)
    assert deleted and deleted.related == (new,)
    assert not await db.scalar(query)


async def test_retired_evidence_is_read_from_its_own_scope_and_rechecked_after_rotation(
    db, client, main_run, monkeypatch
):
    from datetime import UTC, datetime

    from app.schemas.ag_ui_snapshot import AgUiSnapshot
    from app.services import moldy_history
    from app.services.ag_ui_snapshot import conversation_output_policy
    from app.services.returned_turns import ReturnedTurns

    old = UUID(main_run["conversation_id"])
    rid = UUID(main_run["typed_args"]["instruction_ref"])
    revoked = False

    created_at = datetime.now(UTC)

    async def snapshot(db, conversation, ctx):
        policy = await conversation_output_policy(db, conversation, ctx)
        event = {
            "thread_id": str(conversation.id),
            "output_policy_version": policy.version if policy and policy.mode != "off" else None,
            "messages": [],
            "message_links": [],
        }
        if conversation.id == old:
            event.update(
                active_tip_message_id="origin",
                messages=[{"role": "assistant", "id": "origin", "content": "이전 보고서 32건"}],
                message_links=[
                    {
                        "message_id": "origin",
                        "physical_run_id": str(rid),
                        "created_at": created_at,
                    }
                ],
            )
        return AgUiSnapshot.model_validate(event)

    async def access(db, ctx, cid):
        return ReturnedTurns({rid}, {rid} if revoked else set(), set())

    monkeypatch.setattr(moldy_history, "load_ag_ui_snapshot", snapshot)
    monkeypatch.setattr("app.services.returned_turns.returned_turns", access)
    url = "/api/moldy/history"
    req = {
        "conversation_id": str(old),
        "main": main_run["main"],
        "kind": "history",
        "query": "보고서",
    }
    initial = (await client.post(url, json=req)).json()["items"][0]
    await changed(db)
    response = await client.post(SESSIONS, json=follow(main_run))
    assert response.status_code == 200, response.text
    nxt = response.json()
    assert (await client.post(url, json=req)).status_code == 409
    req.update(
        main={k: nxt[k] for k in req["main"]}, conversation_id=nxt["execution_conversation_id"]
    )
    after = await client.post(url, json=req)
    assert after.status_code == 200, after.text
    assert [r["ref"] for r in after.json()["items"]] == [initial["ref"]]
    timeline = {**req, "kind": "timeline", "query": ""}
    page = await client.post(url, json=timeline)
    assert page.status_code == 200, page.text
    assert page.json()["items"] == after.json()["items"]
    for attr in (
        "main_conversation_id",
        "main_generation",
        "context_revision",
        "execution_conversation_id",
        "checkpoint_id",
    ):
        assert page.json()[attr] == nxt[attr]
    nearby = {**req, "kind": "history_range", "query": initial["ref"]}
    assert (await client.post(url, json=nearby)).json()["items"][0]["text"] == "이전 보고서 32건"
    revoked = True
    assert (await client.post(url, json=timeline)).json()["items"] == []
    assert (await client.post(url, json=req)).json()["items"] == []
    assert (await client.post(url, json=nearby)).status_code == 404
    revoked = False
    prev = await db.get_one(Conversation, old)
    prev.active_branch_checkpoint_id = "unexpected"
    await db.commit()
    assert (await client.post(url, json=req)).status_code in {404, 409}


@pytest.mark.parametrize("prior_completed", [False, True])
async def test_closed_approval_chain_allows_handover_only_after_last_decision(
    db, client, main_run, prior_completed
):
    from datetime import timedelta

    first = (await db.scalars(select(ConversationRun))).one()
    prior = first.metadata_json["moldy_context_policy"]
    assert prior
    first.metadata_json = {**first.metadata_json, "moldy_context_policy": "retired"}
    req = follow(main_run)

    def following(previous: ConversationRun, status: str, source: str) -> ConversationRun:
        return ConversationRun(
            conversation_id=previous.conversation_id,
            agent_id=previous.agent_id,
            user_id=previous.user_id,
            org_id=previous.org_id,
            tenant_id=previous.tenant_id,
            parent_run_id=previous.id,
            source=source,
            run_source="CHAT",
            status=status,
            is_active=False,
            metadata_json={**first.metadata_json},
            created_at=previous.created_at + timedelta(seconds=1),
        )

    if prior_completed:
        interrupted = following(first, "interrupted", "chat")
        db.add(interrupted)
    else:
        first.status = "interrupted"
        interrupted = first
    await db.commit()
    assert not (await client.get(HOME)).json().get("handover_required")
    assert (await client.post(SESSIONS, json=req)).status_code == 409
    pending = following(interrupted, "interrupted", "resume")
    db.add(pending)
    await db.commit()
    assert not (await client.get(HOME)).json().get("handover_required")
    assert (await client.post(SESSIONS, json=req)).status_code == 409
    decision = following(pending, "completed", "resume")
    retired = decision.metadata_json
    assert retired and retired["moldy_context_policy"] == "retired"
    decision.metadata_json = {**retired, "moldy_context_policy": prior}
    db.add(decision)
    await db.commit()
    assert not (await client.get(HOME)).json().get("handover_required")
    decision.metadata_json = retired
    await db.commit()
    assert (await client.get(HOME)).json().get("handover_required") is True
    accepted = await client.post(SESSIONS, json=req)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["main_conversation_id"] == str(first.conversation_id)
    assert accepted.json()["context_revision"] == 2
    assert (
        await db.scalar(select(func.count()).select_from(MoldyContext).filter_by(active=True)) == 1
    )


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("with_choice", [False, True])
async def test_handover_preserves_receipt_but_not_new_admission(
    db, client, main_run, configured, detached_reader, with_choice, monkeypatch
):
    from app.services.conversation_run_state import transition_run
    from tests.conftest import make_agent
    from tests.test_ag_ui_command_http import _body, _endpoint, _remote_predecessor

    monkeypatch.setattr("app.agent_runtime.checkpointer.delete_thread", AsyncMock())
    old = UUID(main_run["conversation_id"])
    url = _endpoint(old)
    body = _body(old)
    opts = {"main": main_run["main"]}
    body["forwardedProps"] = {"moldy": opts}
    remote = await _remote_predecessor(db, old)
    target_id = None
    if with_choice:
        agent = await make_agent(db, name="문헌팀", model_id=configured)
        target_id = str(agent.id)
        await db.commit()
        found = await client.post(
            "/api/moldy/candidates/search",
            json={"trigger": "@", "kinds": ["agent"], "query": "문헌팀"},
        )
        candidate = next(i for i in found.json()["items"] if i["id"] == str(agent.id))
        opts["composerRefs"] = {
            "version": 1,
            "bindings": [
                {
                    "kind": "agent",
                    "id": str(agent.id),
                    "key": "r0",
                    "revision": candidate["revision"],
                }
            ],
            "segments": [{"ref": "r0", "display": "@문헌팀"}, {"text": " 소개"}],
        }
        body["messages"][0]["content"] = "@문헌팀 소개"
    first = await client.post(url, json=body)
    assert first.status_code == 200, first.text
    row = (
        await db.scalars(
            select(ConversationRunInput).filter_by(conversation_id=old, status="pending")
        )
    ).one()
    canceled = await client.delete(
        f"/api/conversations/{old}/run-inputs/{row.id}",
        params={"expected_revision": row.revision},
    )
    assert canceled.status_code == 200, canceled.text
    await transition_run(db, remote, "completed")
    remote.metadata_json = {**(remote.metadata_json or {}), "moldy_context_policy": "old"}
    initial = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    initial.metadata_json = {**(initial.metadata_json or {}), "moldy_context_policy": "old"}
    await db.commit()
    assert (await client.get("/api/moldy/home")).json()["handover_required"]
    assert (await client.post(url, json={**body, "runId": "before"})).status_code == 409
    result = await client.post(SESSIONS, json=follow(main_run))
    assert result.status_code == 200, result.text
    replay = await client.post(url, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.headers["x-moldy-message-id"] == first.headers["x-moldy-message-id"]
    assert (await client.post(url, json={**body, "runId": "after"})).status_code == 409
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 2
    mismatch = {**body, "messages": [{**body["messages"][0], "content": "다른 요청"}]}
    conflict = await client.post(url, json=mismatch)
    assert (
        conflict.status_code == 409 and conflict.json()["error"]["code"] == "AG_UI_RUN_ID_CONFLICT"
    )
    from app.feature_settings import MOLDY_MAIN, with_feature
    from app.models.organization import Organization
    from tests.authz.unit_scope_fixture import TEST_ORG_ID

    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    assert (await client.post(url, json=body)).status_code == 404
    org.settings = with_feature(org.settings, MOLDY_MAIN, None)
    await db.commit()
    assert (await client.post(url, json=body)).status_code == 200
    if target_id:
        assert (await client.delete("/api/agents/" + target_id)).status_code in (200, 204)
        assert (await client.post(url, json=body)).status_code == 404
    removed = await client.delete("/api/conversations/" + str(old))
    assert removed.status_code in (200, 204), removed.text
    assert (await client.post(url, json=body)).status_code == 404
