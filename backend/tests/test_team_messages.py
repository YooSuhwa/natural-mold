from decimal import Decimal
from uuid import uuid4, uuid5

import pytest
from sqlalchemy import select

from app.authz.execution_access import Pins
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation_child_task import ConversationChildTask
from app.models.execution_contract import Participant
from app.models.organization import Organization
from app.models.team import Message, Task, Team
from app.services.execution_contract.identity import ContractError, Scope
from app.team.access import join
from app.team.messages import TeamSession, send, teammates, wait_for_reply
from app.team.settings import TeamPolicy, save_policy
from tests.execution_contract.test_effects import owned

pytestmark = pytest.mark.usefixtures("enable_team_messaging")


async def setup(db, count=2, credentials=()):
    run, actor, fence = await owned(db)
    run.run_source = "CHAT"
    return await members(db, run, actor, fence, count, credentials)


async def members(
    db, run, actor, fence, count, credentials=(), *, namespace="ns", child_credentials=None
):
    ctx = fence.tenant
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {
        **(org.settings or {}),
        "features": {"agents.team_parent": True, "agents.team_peer": True},
    }
    parent = await db.get_one(Agent, run.agent_id)
    child = Agent(
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        user_id=ctx.user_id,
        name="리서처",
        model_id=parent.model_id,
        system_prompt="child",
    )
    db.add(child)
    await db.flush()
    db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=child.id, position=0))
    from app.models.agent_lifecycle import ConversationRunAgent

    run.resource_owner_user_id = run.on_behalf_of_user_id = run.credential_subject_user_id = (
        ctx.user_id
    )
    for item, role in ((parent, "root"), (child, "subagent")):
        if not await db.scalar(
            select(ConversationRunAgent.id).filter_by(run_id=run.id, agent_id_snapshot=item.id)
        ):
            db.add(
                ConversationRunAgent(
                    run_id=run.id,
                    agent_id=item.id,
                    agent_id_snapshot=item.id,
                    role=role,
                    path=[str(parent.id)] if role == "root" else [str(parent.id), str(child.id)],
                    invoker_type="user" if role == "root" else "subagent",
                    resource_owner_user_id=ctx.user_id,
                    credential_subject_user_id=ctx.user_id,
                    on_behalf_of_user_id=ctx.user_id,
                    identity_mode_at_accept=item.identity_mode,
                )
            )
    run.recovery_runtime_digest = "a" * 64
    delegate = Participant(
        **Scope(ctx.tenant_id, ctx.org_id).columns(),
        request_id=actor.request_id,
        run_id=run.id,
        path_id=uuid4(),
        parent_path_id=actor.path_id,
        caller_user_id=ctx.user_id,
        actor_agent_id=child.id,
        run_source="SUBAGENT",
        invoker_type="agent",
        resource_owner_user_id=ctx.user_id,
        on_behalf_of_user_id=ctx.user_id,
        credential_subject_user_id=ctx.user_id,
        billing_scope="caller",
        policy_version=actor.policy_version,
    )
    db.add(delegate)
    for agent in (parent, child):
        await save_policy(
            db, ctx, agent.id, TeamPolicy(revision=0, team_parent=True, team_peer=True)
        )
    await db.commit()
    if child_credentials is not None:
        from dataclasses import replace

        fence = replace(
            fence, credentials=credentials, child_credentials=((child.id, child_credentials),)
        )
    proof = Pins(ctx, credentials)
    root = await join(
        db, fence, actor.participant_id, pins=proof, delegation=None, budget=Decimal("100")
    )
    child_proof = Pins(ctx, child_credentials) if child_credentials is not None else proof
    tasks = [root]
    for i in range(count):
        key = f"delegate-{i}"
        db.add(
            ConversationChildTask(
                run_id=run.id,
                current_run_id=run.id,
                child_agent_id=child.id,
                tool_call_id=key,
                role="agent",
                checkpoint_ns=namespace,
                status="running",
            )
        )
        await db.flush()
        tasks.append(
            await join(
                db,
                fence,
                delegate.participant_id,
                pins=child_proof,
                delegation=uuid5(uuid5(child.id, namespace), key),
            )
        )
    await db.commit()
    proofs = {t.id: proof if t is root else child_proof for t in tasks}
    return [TeamSession(root.team_id, t.id, fence, proofs) for t in tasks]


async def test_questions_pair_by_id_and_tool_replay(db):
    root, a, b = await setup(db)
    assert len(await teammates(db, a)) == 2
    q1 = await send(db, a, "same", "question", "범위?", to=root.task_id, required=True)
    q2 = await send(db, b, "same", "question", "표본?", to=root.task_id)
    await db.commit()
    assert (
        await send(db, a, "same", "question", "범위?", to=root.task_id, required=True)
    ).id == q1.id
    with pytest.raises(ContractError, match="request_conflict"):
        await send(db, a, "same", "question", "changed", to=root.task_id, required=True)
    with pytest.raises(ContractError, match="team_unavailable"):
        await send(db, b, "bad", "reply", "x", question_id=q1.id)
    assert await wait_for_reply(db, a, q1.id, checkpoint="cp", interrupt="interrupt") == "waiting"
    second = await send(db, root, "r2", "reply", "7", question_id=q2.id)
    assert q1.decision == "open" and second.recipient_id == b.task_id
    first = await send(db, root, "r1", "reply", "국내", question_id=q1.id)
    assert first.state == "resume" and first.recipient_id == a.task_id
    assert (await send(db, root, "r1", "reply", "국내", question_id=q1.id)).id == first.id
    assert len((await db.scalars(select(Message))).all()) == 4
    assert (await db.get_one(Team, a.team_id)).held_replies == 0


async def test_cycle_and_revocation(db):
    root, a, b = await setup(db)
    for issuer, target, state in [(a, b, "waiting"), (b, a, "cycle")]:
        q = await send(db, issuer, "q", "question", "몇 건?", to=target.task_id, required=True)
        assert await wait_for_reply(db, issuer, q.id, checkpoint="saved", interrupt="i") == state
    assert (await db.get_one(Task, b.task_id)).state == "running"
    org = await db.get_one(Organization, a.fence.tenant.org_id)
    org.settings = {
        **(org.settings or {}),
        "features": {"agents.team_parent": True, "agents.team_peer": False},
    }
    await db.commit()
    with pytest.raises(ContractError, match="team_unavailable"):
        await send(db, b, "blocked", "share", "개인", to=a.task_id)
    assert len((await db.scalars(select(Message))).all()) == 2


async def test_cannot_send_while_waiting_or_after_instruction_revocation(db, monkeypatch):
    root, a, b = await setup(db)
    q = await send(db, a, "q", "question", "표본?", to=root.task_id, required=True)
    await wait_for_reply(db, a, q.id, checkpoint="saved", interrupt="i")
    with pytest.raises(ContractError):
        await send(db, a, "another", "report", "본문", to=b.task_id)

    async def revoked(*_):
        return False

    monkeypatch.setattr("app.feature_settings.child_instructions_allowed", revoked)
    with pytest.raises(ContractError):
        await send(db, root, "r", "reply", "7", question_id=q.id)


async def test_unrelated_direction_change_does_not_interrupt_and_regrant_cannot_reopen(db):
    root, a, b = await setup(db)
    peer = await db.get_one(Participant, (await db.get_one(Task, a.task_id)).participant_id)
    for revision, enabled in enumerate((False, True), 1):
        await save_policy(
            db,
            a.fence.tenant,
            peer.actor_agent_id,
            TeamPolicy(revision=revision, team_parent=True, team_peer=enabled),
        )
        await db.commit()
        await send(db, a, str(revision), "share", "공유", to=root.task_id)
        with pytest.raises(ContractError):
            await send(db, a, "peer", "share", "공유", to=b.task_id)


async def test_team_input_requires_external_memory_policy_even_after_a_new_turn(db):
    from app.models.conversation import Conversation

    root, a, _ = await setup(db)
    conversation = await db.get_one(Conversation, root.fence.conversation_id)
    assert not conversation.memory_external_content_at
    await send(db, a, "outside", "share", "인용한 내용", to=root.task_id)
    await db.commit()
    await db.refresh(conversation)
    assert conversation.memory_external_content_at


@pytest.mark.parametrize("decision", ["reply", "user"])
async def test_resolved_question_cannot_block_next_authorized_input(db, decision):
    from app.team.delivery import pending
    from app.team.messages import request_user_decision

    root, a, b = await setup(db)
    q = await send(db, a, "first", "question", "몇 건?", to=root.task_id)
    if decision == "user":
        await request_user_decision(db, root, q.id, "사용자가 정할 범위")
    else:
        await send(db, root, "answer", "reply", "4건", question_id=q.id)
    report = await send(db, b, "second", "report", "새 집계", to=root.task_id)
    await db.commit()
    _, _, saved, _, body = await pending(db, root, report.id)
    assert saved.id == report.id and saved.state == "next" and "새 집계" in body
    assert q.read_at is None


@pytest.mark.parametrize(
    ("parent", "peer"), [(False, False), (False, True), (True, False), (True, True)]
)
@pytest.mark.parametrize("instructions", [False, True])
async def test_idle_root_received_only_authorized_history(
    db, monkeypatch, parent, peer, instructions
):
    from sqlalchemy import func

    from app.models.conversation import Conversation
    from app.models.conversation_run import ConversationRun
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.team import Delivery
    from app.team.history import history

    root, child, _ = await setup(db)
    ctx = root.fence.tenant
    conversation = await db.get_one(Conversation, root.fence.conversation_id)
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {
        **(org.settings or {}),
        "features": {"agents.team_parent": parent, "agents.team_peer": peer},
    }
    task = await db.get_one(Task, root.task_id)
    task.state = "idle"
    await db.commit()

    async def child_instructions(*args):
        return instructions

    monkeypatch.setattr("app.feature_settings.child_instructions_allowed", child_instructions)

    async def counts():
        return [
            await db.scalar(select(func.count()).select_from(t))
            for t in (ConversationRun, ConversationRunInput, Delivery)
        ]

    before = await counts()
    if instructions:
        assert (str(task.id) in {t["id"] for t in await teammates(db, child)}) == parent
    else:
        with pytest.raises(ContractError):
            await teammates(db, child)
    for i in range(20):
        op = send(
            db, child, f"idle-{i}", "report" if i < 10 else "share", f"자료 {i}", to=root.task_id
        )
        if instructions and parent:
            assert (await op).state == "history"
        else:
            with pytest.raises(ContractError):
                await op
    await db.commit()
    expected = 20 if instructions and parent else 0
    assert await counts() == before
    assert await db.scalar(select(func.count()).select_from(Message)) == expected
    assert len((await history(db, ctx, conversation))["messages"]) == expected


async def test_recovery_batches_progress_past_deferred_replies(db, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.config import settings
    from app.team import expiry, wakeup

    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr(expiry, "WAKE_BATCH", 2)
    root, a, b = await setup(db)
    rows = [
        await send(db, sender, str(i), "question", "확인?", to=root.task_id)
        for i, sender in enumerate((a, b, a, b, a))
    ]
    for row in rows:
        row.state = "hold"
        row.expires_at = rows[0].expires_at
    task = await db.get_one(Task, root.task_id)
    task.state = "idle"
    await db.commit()
    ids = sorted(row.id for row in rows)
    batches, seen = [], []
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)

    def platform():
        batches.append(len(seen))
        return sessions()

    async def attempt(session, ctx, mid):
        assert ctx == root.fence.tenant
        seen.append(mid)
        return mid == ids[-1]

    monkeypatch.setattr(wakeup, "try_queue", attempt)
    assert await expiry.wake_replies(platform, lambda ctx: sessions()) == 1
    assert seen == ids
    assert batches == [0, 2, 4]


async def test_peer_scope_exposes_only_declared_public_work(db):
    _, a, b = await setup(db)
    agent = (await db.scalars(select(Agent).filter_by(name="리서처"))).one()
    agent.description = "해외 표본 7건"
    await db.commit()

    async def peer():
        return next(t for t in await teammates(db, a) if t["id"] == str(b.task_id))

    assert "scope" not in await peer()
    agent.description = "공개 업무 범위 · 해외 인터뷰\n비공개 표본 7건"
    await db.commit()
    assert (await peer())["scope"] == "해외 인터뷰"
    assert "7" not in (await peer())["scope"]
    agent.description = None
    await db.commit()
    assert "scope" not in await peer()
