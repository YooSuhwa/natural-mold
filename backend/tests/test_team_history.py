from uuid import uuid4

import pytest

from app.models.conversation import Conversation
from app.models.team import Task
from app.services.execution_contract.identity import ContractError
from app.team.history import Choice, decide, history
from app.team.messages import request_user_decision, send
from tests.test_team_messages import setup

pytestmark = pytest.mark.usefixtures("enable_team_messaging")


@pytest.mark.parametrize(
    ("required", "choice", "outcome"),
    [(False, "skip", "skip"), (True, "stop", "canceled"), (True, "answer", "decision")],
)
async def test_user_decision_is_exclusive_and_scoped(db, required, choice, outcome):
    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    assert not (await history(db, ctx, conv))["messages"]
    q = await send(db, a, "ask", "question", "목표?", to=b.task_id, required=required)
    await request_user_decision(db, b, q.id, "제품 범위를 정해 주세요.")
    await db.commit()
    original = await history(db, ctx, conv)
    assert original["messages"][0]["pending"]
    with pytest.raises(ContractError):
        await send(db, b, "late", "reply", "서울", question_id=q.id)
    args = Choice(version=q.version, action=choice, text="국내" if choice == "answer" else "")
    with pytest.raises(ContractError):
        await decide(db, ctx, uuid4(), root.team_id, q.id, args)
    if required:
        with pytest.raises(ContractError):
            await decide(
                db, ctx, conv.id, root.team_id, q.id, Choice(version=q.version, action="skip")
            )
    await db.rollback()
    await db.refresh(conv)
    await db.refresh(q)
    assert q.decision == "user" and q.version == args.version
    await decide(db, ctx, conv.id, root.team_id, q.id, args)
    await db.commit()
    assert q.decision == outcome
    with pytest.raises(ContractError):
        await decide(db, ctx, conv.id, root.team_id, q.id, args)
    latest = await history(db, ctx, conv)
    assert not latest["messages"][0]["pending"] and latest["cursor"] != original["cursor"]
    assert (await db.get_one(Task, b.task_id)).state == "running"
    conv.active_branch_checkpoint_id = "new"
    await db.commit()
    assert (await history(db, ctx, conv))["messages"] == []


async def test_missing_admission_pin_hides_both_sides(db):
    from sqlalchemy import delete

    from app.models.agent_lifecycle import ConversationRunAgent

    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    await send(db, a, "scope", "question", "국내만?", to=b.task_id)
    await db.commit()
    assert len((await history(db, ctx, conv))["messages"]) == 1
    await db.execute(delete(ConversationRunAgent).where(ConversationRunAgent.role == "subagent"))
    await db.commit()
    assert not (await history(db, ctx, conv))["messages"]


async def test_credential_revision_is_rechecked_on_history_and_decision(db):
    from app.models.credential import Credential
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.execution_contract.test_effects import owned
    from tests.test_team_messages import members

    ctx = unit_context(TEST_USER_ID)
    run, actor, fence = await owned(db)
    run.run_source = "CHAT"
    cred = Credential(
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        user_id=ctx.user_id,
        definition_key="test",
        name="fixture",
        data_encrypted="stub",
        key_id="fixture",
    )
    db.add(cred)
    await db.flush()
    root, a, b = await members(db, run, actor, fence, 2, ((cred.id, cred.connection_revision),))
    conv = await db.get_one(Conversation, run.conversation_id)
    q = await send(db, a, "one", "question", "몇 건?", to=root.task_id)
    await request_user_decision(db, root, q.id, "사용자 확인")
    await db.commit()
    assert (await history(db, ctx, conv))["messages"][0]["pending"]
    cred.data_encrypted = "reconnected"
    await db.commit()
    assert not (await history(db, ctx, conv))["messages"]
    with pytest.raises(ContractError):
        await decide(
            db,
            ctx,
            conv.id,
            root.team_id,
            q.id,
            Choice(action="answer", version=q.version, text="네"),
        )


async def test_revoking_a_source_also_blocks_derived_summary_and_next_model(db):
    from app.chat_recovery.fence import ExecutionPermissionChanged, authorize_boundary
    from app.models.organization import Organization
    from app.team.access import clock

    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    original = await send(db, a, "raw", "share", "비공개 표식", to=b.task_id)
    original.read_at = await clock(db)
    original.state = "consumed"
    original.consuming_run_id = root.fence.run_id
    original.consuming_checkpoint = "first"
    await db.commit()
    summary = await send(db, b, "summary", "report", "표식의 요약", to=root.task_id)
    summary.read_at = await clock(db)
    summary.state = "consumed"
    summary.consuming_run_id = root.fence.run_id
    summary.consuming_checkpoint = "second"
    await db.commit()
    assert len((await history(db, ctx, conv))["messages"]) == 2
    await authorize_boundary(db, root.fence, "model")
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {"features": {"agents.team_parent": True, "agents.team_peer": False}}
    await db.commit()
    assert not (await history(db, ctx, conv))["messages"]
    with pytest.raises(ContractError):
        await send(db, b, "forward", "report", "재전달", to=root.task_id)
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, root.fence, "model")


async def test_missing_source_record_prevents_inherited_context_reuse(db):
    from app.chat_recovery.fence import ExecutionPermissionChanged, authorize_boundary
    from app.team.access import clock

    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    source = await send(db, a, "input", "share", "대상", to=b.task_id)
    source.read_at = await clock(db)
    source.state = "consumed"
    source.consuming_run_id = root.fence.run_id
    source.consuming_checkpoint = "prior"
    await db.commit()
    result = await send(db, b, "output", "report", "요약", to=root.task_id)
    result.read_at = await clock(db)
    result.state = "consumed"
    result.consuming_run_id = root.fence.run_id
    result.consuming_checkpoint = "summary"
    await db.commit()
    await db.delete(source)
    await db.commit()
    assert not (await history(db, ctx, conv))["messages"]
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, root.fence, "model")


async def test_history_follows_committed_sequence_even_if_wall_clock_moves_back(db):
    from datetime import timedelta

    root, a, b = await setup(db)
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    earlier = await send(db, a, "first", "report", "먼저", to=root.task_id)
    later = await send(db, b, "second", "share", "나중", to=root.task_id)
    later.created_at = earlier.created_at - timedelta(seconds=5)
    await db.commit()
    result = await history(db, root.fence.tenant, conv)
    assert [entry["text"] for entry in result["messages"]] == ["먼저", "나중"]


async def test_emergency_stop_preserves_authorized_history_but_blocks_new_writes(db, monkeypatch):
    from app.config import settings

    root, a, b = await setup(db)
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    q = await send(db, a, "q", "question", "기준은?", to=b.task_id)
    await request_user_decision(db, b, q.id, "사용자가 정할 범위")
    await db.commit()
    monkeypatch.setattr(settings, "team_messaging_enabled", False)
    ctx = root.fence.tenant
    result = await history(db, ctx, conv)
    assert result["messages"][0]["text"] == "기준은?"
    assert not result["messages"][0]["pending"]
    with pytest.raises(ContractError):
        await send(db, a, "new", "share", "전송 금지", to=b.task_id)
    with pytest.raises(ContractError):
        await decide(
            db,
            ctx,
            conv.id,
            root.team_id,
            q.id,
            Choice(action="answer", version=q.version, text="서울"),
        )


async def test_followup_cannot_reuse_a_revoked_source_even_after_request_rollover(db):
    from dataclasses import replace

    from app.chat_recovery.fence import ExecutionPermissionChanged
    from app.models.organization import Organization
    from app.team.access import clock
    from app.team.context import require_current_context

    root, a, b = await setup(db)
    original = await send(db, a, "raw", "share", "외부 공개 금지", to=b.task_id)
    original.read_at = await clock(db)
    original.state = "consumed"
    original.consuming_run_id = root.fence.run_id
    original.consuming_checkpoint = "first"
    await db.commit()
    summary = await send(db, b, "summary", "report", "파생 내용", to=root.task_id)
    summary.created_at = original.created_at
    summary.state = "consumed"
    summary.read_at = await clock(db)
    summary.consuming_run_id = root.fence.run_id
    summary.consuming_checkpoint = "second"
    await db.commit()
    later = replace(root.fence, run_id=uuid4())
    await require_current_context(db, later)
    ctx = later.tenant
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {"features": {"agents.team_parent": True, "agents.team_peer": False}}
    await db.commit()
    with pytest.raises(ExecutionPermissionChanged):
        await require_current_context(db, later)
    await require_current_context(db, replace(later, conversation_id=uuid4()))
    conv = await db.get_one(Conversation, later.conversation_id)
    assert not (await history(db, ctx, conv))["messages"]


@pytest.mark.parametrize("via_team", [True, False])
async def test_stopping_one_of_two_delegations_cancels_the_worker_and_its_wait_only(db, via_team):
    from sqlalchemy import select

    from app.models.conversation_child_task import ConversationChildTask
    from app.services.child_tasks_api import cancel_child
    from app.team.messages import wait_for_reply

    root, a, b = await setup(db)
    ctx = root.fence.tenant
    cid = root.fence.conversation_id
    q = await send(db, a, "ask", "question", "집계 범위?", to=root.task_id, required=True)
    await request_user_decision(db, root, q.id, "사용자 선택 필요")
    await wait_for_reply(db, a, q.id, checkpoint="cp", interrupt="reply")
    untouched = await send(db, b, "ask", "question", "목표?", to=root.task_id)
    await db.commit()
    first, second = (
        await db.scalars(select(ConversationChildTask).order_by(ConversationChildTask.tool_call_id))
    ).all()
    if via_team:
        await decide(db, ctx, cid, root.team_id, q.id, Choice(version=q.version, action="stop"))
        await db.commit()
    else:
        await cancel_child(db, cid, first.id, ctx)
    await db.refresh(first)
    await db.refresh(second)
    await db.refresh(q)
    await db.refresh(untouched)
    assert (first.status, second.status) == ("cancelled", "running")
    assert q.decision == "canceled" and untouched.decision == "open"
    stopped = await db.get_one(Task, a.task_id, populate_existing=True)
    assert stopped.state == "canceled" and not stopped.waiting_for
    with pytest.raises(ContractError):
        await send(db, root, "late", "reply", "늦음", question_id=q.id)


async def test_cursor_advances_only_for_the_visible_prefix_and_resets_after_revocation(db):
    from sqlalchemy import delete

    from app.models.agent_lifecycle import ConversationRunAgent
    from app.team.history import TeamHistory

    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    original = await send(db, a, "first", "share", "기준", to=root.task_id)
    await db.commit()
    before = await history(db, ctx, conv)
    await db.commit()
    later = await send(db, b, "second", "report", "두 번째", to=root.task_id)
    last = await send(db, a, "third", "report", "세 번째", to=root.task_id)
    await db.commit()
    updates = TeamHistory.model_validate(await history(db, ctx, conv, after=before["cursor"]))
    assert updates.previous == before["cursor"]
    assert [m.id for m in updates.messages] == [later.id, last.id]
    first, second = updates.events
    assert first.previous == before["cursor"] and first.message_id == later.id
    assert second.previous == first.cursor and second.message_id == last.id
    assert second.cursor == updates.cursor
    duplicate = await history(db, ctx, conv, after=updates.cursor)
    assert not duplicate["messages"] and not duplicate["events"]
    gap = await history(db, ctx, conv, after=first.cursor)
    assert [m["id"] for m in gap["messages"]] == [last.id]
    reset = await history(db, ctx, conv, after="expired")
    assert reset["previous"] is None
    assert [m["id"] for m in reset["messages"]] == [original.id, later.id, last.id]
    await db.commit()
    await db.execute(delete(ConversationRunAgent).where(ConversationRunAgent.role == "subagent"))
    await db.commit()
    revoked = await history(db, ctx, conv, after=updates.cursor)
    assert revoked["previous"] is None and not revoked["messages"] and not revoked["events"]
    assert revoked["cursor"] != updates.cursor


@pytest.mark.parametrize("prepared", [True, False])
async def test_private_team_input_never_becomes_a_portable_memory(db, prepared):
    import json

    from sqlalchemy import select

    from app.agent_runtime.tools.memory import build_memory_tools
    from app.chat_recovery.fence import run_fence_scope
    from app.models.memory import MemoryProposal, MemoryRecord
    from tests.conftest import TestSession

    root, child, _ = await setup(db)
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    await send(db, child, "secret", "report", "비공개 자료", to=root.task_id)
    await db.commit()
    tools = build_memory_tools(
        context=root.fence.tenant,
        agent_id=str(conv.agent_id),
        conversation_id=str(conv.id),
        is_trigger_mode=False,
        session_factory=TestSession,
        prepared=prepared,
    )
    with run_fence_scope(root.fence):
        save = next(t for t in tools if t.name == "save_user_memory")
        reply = json.loads(await save.ainvoke({"content": "사용자는 비공개 자료를 요약합니다."}))
        assert reply["memory_event"] == "memory_rejected"
    assert not await db.scalar(select(MemoryProposal.id))
    assert not await db.scalar(select(MemoryRecord.id))


async def test_private_reference_read_cannot_authorize_a_child_or_survive_replacement(
    db, tmp_path, monkeypatch
):
    from app.chat_recovery.fence import (
        ExecutionPermissionChanged,
        authorize_boundary,
        run_fence_scope,
    )
    from app.config import settings
    from app.conversation_reference.queries import ReferenceScope, pin_references
    from app.conversation_reference.tools import build_reference_tools
    from app.models.agent import Agent
    from app.models.conversation_artifact import ConversationArtifact
    from app.team.context import can_read_thread
    from tests.conftest import TestSession
    from tests.test_conversation_reference import _allow, _artifact, _conversation

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    root, child, _ = await setup(db)
    token = root.fence
    conv = await db.get_one(Conversation, token.conversation_id)
    agent = await db.get_one(Agent, conv.agent_id)
    await _allow(db)
    earlier = await _conversation(db, agent, "개인 자료")
    await db.commit()
    keep = await _artifact(earlier.id, agent.id, tmp_path, "allowed.html")
    unused = await _artifact(earlier.id, agent.id, tmp_path, "unread.html")
    scope = await pin_references(
        db, ReferenceScope(token.tenant, agent.id, conv.id, run_id=token.run_id)
    )
    tools = {tool.name: tool for tool in build_reference_tools(scope, session_factory=TestSession)}
    await db.commit()
    with run_fence_scope(token):
        assert "allowed.html" in await tools["read_artifact"].ainvoke({"artifact_id": str(keep)})
    from app.models.conversation_artifact import ArtifactVersion

    artifact = await db.get_one(ConversationArtifact, keep)
    version = await db.get_one(ArtifactVersion, artifact.current_version_id)
    path = tmp_path / "objects" / version.object_key
    original = path.read_bytes()
    path.write_bytes(b"x" * len(original))
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, token, "resume")
    assert not await can_read_thread(db, token.tenant, conv.id)
    path.write_bytes(original)
    (await db.get_one(ConversationArtifact, unused)).status = "deleted"
    artifact.display_name, earlier.title = "renamed.html", "새 이름"
    await db.commit()
    await authorize_boundary(db, token, "model")
    assert not await can_read_thread(db, token.tenant, conv.id, public=True)
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, token, "child")
    q = await send(db, child, "ask", "question", "문의", to=root.task_id)
    with pytest.raises(ContractError):
        await send(db, root, "restricted", "reply", "개인 자료 요약", question_id=q.id)
    (await db.get_one(ConversationArtifact, keep)).status = "deleted"
    await db.commit()
    assert not await can_read_thread(db, token.tenant, conv.id)
    for action in ("model", "send", "resume", "publish", "prepare"):
        with pytest.raises(ExecutionPermissionChanged):
            await authorize_boundary(db, token, action)


async def test_file_context_rebuild_keeps_only_authorized_originals(db, tmp_path):
    from app.chat_recovery.fence import ExecutionPermissionChanged, authorize_boundary
    from app.models.conversation_run_input import ConversationRunInput
    from app.schemas.chat_resource_context import ChatResourceContextRequest, ChatResourceReference
    from app.services.chat_resource_context import ChatResourceContextResolver, ResourceContextScope
    from app.services.chat_resource_context_payload import apply_frozen_resource_context
    from app.team.sources import rebuild
    from tests.test_chat_resource_context_support import seed_context_attachment

    root, a, b = await setup(db)
    fence = root.fence
    conv = await db.get_one(Conversation, fence.conversation_id)
    scope = ResourceContextScope(fence.tenant, conv.agent_id, conv.id)
    files = []
    for name in ("keep", "remove"):
        folder = tmp_path / name
        folder.mkdir()
        row = await seed_context_attachment(db, conv.id, folder)
        (folder / "context.txt").write_text(name)
        files.append(row)
    frozen = await ChatResourceContextResolver(db, scope).resolve(
        ChatResourceContextRequest(
            resources=[ChatResourceReference(kind="file", id=item.id) for item in files]
        )
    )
    db.add(
        ConversationRunInput(
            conversation_id=conv.id,
            agent_id=conv.agent_id,
            user_id=conv.user_id,
            run_id=fence.run_id,
            client_request_id="files",
            source="chat",
            status="claimed",
            position=1,
            input_payload=apply_frozen_resource_context({}, frozen),
        )
    )
    await db.commit()
    await send(db, a, "context", "report", "확인", to=root.task_id)
    await db.commit()
    await authorize_boundary(db, fence, "model")
    (tmp_path / "remove" / "context.txt").write_text("different")
    assert [x.text for x in await rebuild(db, scope, frozen.resources)] == ["keep"]
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, fence, "resume")
    assert not (await history(db, fence.tenant, conv))["messages"]
    with pytest.raises(ContractError):
        await send(db, a, "post", "share", "파생", to=b.task_id)
    (tmp_path / "remove" / "context.txt").write_text("remove")
    await authorize_boundary(db, fence, "resume")
    await db.delete(files[0])
    await db.commit()
    assert [x.text for x in await rebuild(db, scope, frozen.resources)] == ["remove"]


async def test_peer_links_are_per_invocation_even_for_one_registered_agent(db):
    from sqlalchemy import select

    from app.models.conversation_child_task import ConversationChildTask

    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    await send(db, a, "source", "question", "해외 표본 수?", to=b.task_id)
    await db.commit()
    first, second = list(
        await db.scalars(
            select(ConversationChildTask)
            .filter_by(current_run_id=root.fence.run_id)
            .order_by(ConversationChildTask.tool_call_id)
        )
    )
    assert first.child_agent_id == second.child_agent_id
    (row,) = (await history(db, ctx, conv))["messages"]
    assert row["from_child_task_id"] == first.id
    assert row["to_child_task_id"] == second.id
    second.checkpoint_ns += "-different"
    await db.commit()
    (row,) = (await history(db, ctx, conv))["messages"]
    assert row["to_child_task_id"] is None


@pytest.mark.usefixtures("quoted_team_budget")
async def test_earlier_report_in_same_input_as_reply_still_checks_its_author(db):
    from app.chat_recovery.fence import ExecutionPermissionChanged, authorize_boundary
    from app.models.execution_contract import Reservation
    from app.models.organization import Organization
    from app.team.access import clock
    from app.team.context import can_read_thread, dependencies
    from app.team.delivery import prepare
    from tests.test_team_delivery import QUOTE

    root, author, asker, peer = await setup(db, count=3)
    report = await send(db, author, "data", "report", "자료", to=asker.task_id)
    q = await send(db, asker, "query", "question", "몇 건?", to=peer.task_id, required=True)
    q.read_at = await clock(db)
    q.state = "consumed"
    q.consuming_checkpoint = "received-question"
    q.consuming_run_id = root.fence.run_id
    await db.commit()
    reply = await send(db, peer, "response", "reply", "두 건", question_id=q.id)
    await db.commit()
    delivery = await prepare(db, asker, report.id, QUOTE)
    await db.commit()
    delivery.state = "dispatched"
    reservation = await db.get_one(Reservation, delivery.reservation_id)
    reservation.state = "dispatching"
    for message in (report, reply):
        message.consuming_run_id = root.fence.run_id
        message.consuming_generation = root.fence.generation
        message.state = "inflight"
    await db.commit()
    with pytest.raises(ContractError):
        dependencies([report, q, reply], asker.task_id)
    await authorize_boundary(db, root.fence, "model")
    assert not await can_read_thread(db, root.fence.tenant, root.fence.conversation_id)
    delivery.generation += 1
    await db.commit()
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, root.fence, "model")
    delivery.generation -= 1
    delivery.active = False
    await db.commit()
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, root.fence, "model")
    delivery.active = True
    report.state = "consumed"
    await db.commit()
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, root.fence, "model")
    report.state = "inflight"
    org = await db.get_one(Organization, root.fence.tenant.org_id)
    org.settings = {"features": {"agents.team_parent": True, "agents.team_peer": False}}
    await db.commit()
    with pytest.raises(ExecutionPermissionChanged):
        await authorize_boundary(db, root.fence, "model")


@pytest.mark.parametrize("fault", [None, "missing", "revoked"])
async def test_decision_during_model_authorization(
    concurrent_sqlite_sessions, db, monkeypatch, fault
):
    from tests.sqlite_test_engine import TestSession

    root, child, _ = await setup(db)
    await decision_during_authorization(db, root, child, TestSession, monkeypatch, fault)


async def decision_during_authorization(db, root, child, readers, monkeypatch, fault):
    from app.chat_recovery.fence import ExecutionPermissionChanged
    from app.models.organization import Organization
    from app.models.team import Team
    from app.team import context
    from app.team.access import clock

    fence = root.fence
    q = await send(
        db, child, "ask", "question", "외부도 포함할까요?", to=root.task_id, required=True
    )
    q.state = "consumed"
    q.read_at = await clock(db)
    q.consuming_run_id = fence.run_id
    q.consuming_checkpoint = "original"
    await request_user_decision(db, root, q.id, "집계 범위를 확인해 주세요.")
    await db.commit()
    find = context.context_teams

    async def with_decision(reader, ctx, conversation_id):
        teams = await find(reader, ctx, conversation_id)
        assert len(teams) == 1 and teams[0].sequence == 1
        choice = Choice(version=q.version, action="answer", text="내부만 포함")
        await decide(db, ctx, conversation_id, root.team_id, q.id, choice)
        team = await db.get_one(Team, root.team_id)
        assert team.sequence == 2
        if fault == "missing":
            team.sequence += 1
        if fault == "revoked":
            org = await db.get_one(Organization, ctx.org_id)
            org.settings = {**org.settings, "features": {"agents.team_parent": False}}
        await db.commit()
        assert teams[0].sequence == 1
        return teams

    monkeypatch.setattr(context, "context_teams", with_decision)
    async with readers() as reader:
        if fault:
            with pytest.raises(ExecutionPermissionChanged):
                await context.require_current_context(reader, fence)
        else:
            await context.require_current_context(reader, fence)


async def test_team_restore_keeps_tool_definitions_with_and_without_credentials(db):
    from app.authz.execution_access import Pins
    from app.authz.execution_pins import ResourcePin
    from app.authz.tool_definitions import DefinitionPin
    from app.models.team import Team
    from app.team.access import encode_pins, stored_pins

    root, child = await setup(db, count=1)
    ctx = root.fence.tenant
    team = await db.get_one(Team, child.team_id)
    task = await db.get_one(Task, child.task_id)
    pin = DefinitionPin("mcp", uuid4(), "server-tool-v1", True)
    old = ResourcePin(uuid4(), "before", "tool", uuid4(), "shared")
    pins = Pins(
        ctx,
        (
            (uuid4(), "v1"),
            old,
            DefinitionPin("tool", uuid4(), "free", False),
            ResourcePin(uuid4(), "v2", "mcp_server", uuid4(), "per_user", pin),
        ),
    )
    task.credential_refs = encode_pins(pins)
    await db.commit()
    assert await stored_pins(db, ctx, team, task.id) == pins
    task.credential_refs = task.credential_refs.replace('"required": true', '"required": null')
    await db.commit()
    with pytest.raises(ContractError):
        await stored_pins(db, ctx, team, task.id)
