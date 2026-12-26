from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import delete, func, select

from app.async_tasks import results
from app.config import settings
from app.conversation_gate.runtime_ids import new_model_call_id
from app.exceptions import AppError
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.models.memory import AgentMemorySettings
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.schemas.conversation_gate import ConversationGateConfig
from app.services.ag_ui_start_input import start_message_id
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.conftest import make_agent, override_get_current_user
from tests.test_ag_ui_snapshot_history import _checkpoint
from tests.test_async_tasks import background_work_on as background_work_on
from tests.test_async_tasks import parent as parent
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_delegations import ROUTE, followup, review
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


async def config(db, mode):
    await _publish_policy(
        db,
        ConversationGateConfig(
            web_mode="off" if mode == "off" else "enforce",
            on_detection="block" if mode == "block" else "redact",
            prohibit_original=mode != "off",
            required_detector="common",
        ),
    )


class Archive:
    def __init__(self, cid, rid):
        self.cid = str(cid)
        self.rid = str(rid)
        self.msgs = []

    async def alist(self, config):
        assert config["configurable"]["thread_id"] == self.cid
        record = _checkpoint(
            "1f1ee397-719c-6f70-8000-0519d9e352e2", None, self.msgs, thread=self.cid
        )
        record.metadata = {"moldy_run_id": self.rid, "moldy_tenant_id": str(OWNER.tenant_id)}
        record.pending_writes = []
        yield record


async def counts(db):
    return tuple(
        [
            await db.scalar(select(func.count()).select_from(t))
            for t in [ConversationRun, ConversationRunInput, SpendEvent, TokenUsage]
        ]
    )


TEXT = "도서 열람판 회신 표본"


@pytest.fixture
async def restored(db, client, main_run, configured, monkeypatch, request):
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr(
        "app.services.ag_ui_read_access.authenticated_actor",
        AsyncMock(
            return_value=replace(
                await override_get_current_user(), is_super_user=OWNER.is_super_user
            )
        ),
    )
    await config(db, request.param)

    launch = AsyncMock(return_value=None)
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    target = await make_agent(db, name="조사", model_id=configured, runtime_policy={"version": 1})
    db.add(AgentMemorySettings(agent_id=target.id, memory_policy_override="off"))
    await db.commit()
    data = review(main_run, target.id)
    res = await client.post(ROUTE, json=data)
    assert res.status_code == 200, res.text
    proposal = res.json()
    assert proposal["action"] == "link" and proposal["instruction"] is None
    assert not await db.scalar(select(AgentSubAgentLink.parent_agent_id))
    link = {
        **data,
        "request_id": str(uuid4()),
        "operation": "link",
        "confirmation_id": proposal["confirmation_id"],
    }
    linked = await client.post(ROUTE, json=link)
    assert linked.status_code == 200, linked.text
    assert linked.json()["action"] == "next_turn"
    assert (await client.post(ROUTE, json=link)).json() == linked.json()
    assert (await db.scalars(select(AgentSubAgentLink.sub_agent_id))).one() == target.id
    res = await client.post(ROUTE, json=review(main_run, target.id))
    assert res.status_code in (404, 409), res.text
    assert not await db.scalar(select(IndependentChatJob.id))
    body = await followup(db, main_run)
    res = await client.post(ROUTE, json=review(body, target.id))
    assert res.status_code == 200, res.text
    assert res.json()["action"] == "delegate"
    assert res.json()["instruction"] == "새 연구 범위를 확인해 주세요."
    ref = {"target_id": str(target.id), "confirmation_id": res.json()["confirmation_id"]}
    body["typed_args"]["delegation"] = ref
    started = await client.post(WORK, json=body)
    assert started.status_code == 201, started.text
    replay = await client.post(WORK, json=body)
    assert replay.status_code == 200 and replay.json()["work_id"] == started.json()["work_id"]
    job = (await db.scalars(select(IndependentChatJob))).one()
    assert job.child_agent_id == target.id and job.parent_agent_id != target.id
    assert str(job.child_conversation_id) not in started.text

    child = await db.get_one(ConversationRun, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="moldy-eg-e-r")
    await transition_run(db, child, "completed")
    await db.commit()
    receipt = await results.deliver_result(db, job, OWNER)
    assert receipt and receipt.input
    q = receipt.input
    await db.commit()
    assert await claim_next_input(db, conversation_id=job.parent_conversation_id, context=OWNER)
    run = await db.get_one(ConversationRun, q.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-main")
    await transition_run(db, run, "completed")
    await db.commit()
    a = Archive(job.parent_conversation_id, q.run_id)
    a.msgs = [
        HumanMessage(content="업무 자료가 도착했습니다.", id=str(q.id)),
        AIMessage(content=TEXT, id="c67e4bb2-aeea-410e-bf12-2337bf81869f"),
    ]
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: a)
    return target.id, body, q, a


async def returned_views(client, cid, run_id, data):
    url = f"/api/conversations/{cid}/ag-ui"
    return [
        await client.get(url + "/snapshot"),
        await client.get(url + "/snapshot?display=true"),
        await client.get(url + "/history-page"),
        await client.get(url + f"/snapshot?runId={run_id}"),
        await client.get(f"/api/conversations/{cid}/messages"),
        await client.get(f"/api/conversations/{cid}/messages?view=export"),
        await client.post("/api/moldy/history", json=data),
    ]


@pytest.mark.parametrize("restored", ["mask"], indirect=True)
@pytest.mark.parametrize("position", [-1, 0], ids=["provider", "unreceipted-question"])
@pytest.mark.parametrize("unsafe_id", ["010-1234-5678", "user@example.com"])
async def test_a_stored_message_id_that_is_private_text_is_blocked(
    client, restored, position: int, unsafe_id: str
) -> None:
    _, body, q, archive = restored
    cid = body["conversation_id"]
    data = {"conversation_id": cid, "main": body["main"], "kind": "history", "query": "열람판"}
    archive.msgs[position].id = unsafe_id
    responses = await returned_views(client, cid, q.run_id, data)
    assert len(responses) == 7
    for response in responses:
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
        assert TEXT not in response.text
        assert unsafe_id not in response.text


@pytest.mark.parametrize("restored", ["mask"], indirect=True)
@pytest.mark.parametrize(
    ("position", "stored_id"),
    [
        (-1, "deadcafe-abcd-4bad-8fac-a01012345678"),
        (0, "2a202677-a493-475b-a734-1412ed5a14bf"),
    ],
    ids=["provider", "unreceipted-question"],
)
async def test_a_stored_random_uuid_does_not_close_the_conversation(
    client, restored, position: int, stored_id: str
) -> None:
    _, body, q, archive = restored
    cid = body["conversation_id"]
    data = {"conversation_id": cid, "main": body["main"], "kind": "history", "query": "열람판"}
    archive.msgs[position].id = stored_id
    for response in await returned_views(client, cid, q.run_id, data):
        assert response.status_code == 200


@pytest.mark.parametrize("restored", ["off", "mask"], indirect=True)
@pytest.mark.parametrize("withdraw", ["delete", "unlink"])
async def test_revoke(db, client, restored, withdraw):
    target, body, q, a = restored
    cid = body["conversation_id"]
    data = {"conversation_id": cid, "main": body["main"], "kind": "history", "query": "열람판"}
    before = await returned_views(client, cid, q.run_id, data)
    assert len(before) == 7
    for r in before:
        assert r.status_code == 200, (r.request.url.path, r.status_code)
        assert TEXT in r.text, r.request.url.path
    ref = before[-1].json()["items"][0]["ref"]
    if withdraw == "delete":
        removed = await client.delete(f"/api/agents/{target}")
        assert removed.status_code in (200, 204)
    else:
        await db.execute(delete(AgentSubAgentLink).where(AgentSubAgentLink.sub_agent_id == target))
        await db.commit()
    from app.models.conversation import Conversation
    from app.services.ag_ui_read_access import require_read_run

    conv = await db.get_one(Conversation, q.conversation_id)
    baseline = await counts(db)
    with pytest.raises(AppError) as denied:
        await require_read_run(db, conversation=conv, context=OWNER, run_id=q.run_id)
    assert denied.value.status == 404
    after = await returned_views(client, cid, q.run_id, data)
    after.append(
        await client.post(
            "/api/moldy/history", json={**data, "kind": "history_range", "query": ref}
        )
    )
    assert baseline == await counts(db)
    assert [r.status_code for r in after] == [200, 200, 200, 404, 200, 404, 200, 404]
    for r in after:
        assert all(
            needle not in r.text
            for needle in (
                TEXT,
                str(q.run_id),
                str(q.id),
                str(q.sender_task_id),
                str(target),
                str(a.msgs[-1].id),
            )
        )


@pytest.mark.parametrize("restored", ["off"], indirect=True)
async def test_changes_during_snapshot(db, client, restored, monkeypatch):
    from app.services import ag_ui_snapshot as reader
    from tests.conftest import TestSession

    target, body, q, a = restored
    url = f"/api/conversations/{a.cid}/ag-ui/snapshot?display=true"
    assert TEXT in (await client.get(url)).text
    original = reader.load_snapshot_display

    async def revoke_during_read(*args, **kw):
        display = await original(*args, **kw)
        async with TestSession() as writer:
            await writer.execute(
                delete(AgentSubAgentLink).where(AgentSubAgentLink.sub_agent_id == target)
            )
            await writer.commit()
        return display

    monkeypatch.setattr(reader, "load_snapshot_display", revoke_during_read)
    res = await client.get(url)
    assert TEXT not in res.text and res.status_code in (404, 409)


@pytest.mark.parametrize("restored", ["off"], indirect=True)
async def test_ordinary_turn_still_readable(db, client, restored, monkeypatch):

    target, body, q, a = restored
    previous = body["typed_args"]["instruction_ref"]
    unrelated = "보존할 독립 발화"
    safe = [
        HumanMessage(content="질문입니다.", id=str(uuid4())),
        AIMessage(content=unrelated, id=str(uuid4())),
    ]

    async def history(config):
        prior = "1f1ee397-719c-6f70-8000-0519d9e352e1"
        for key, previous_key, owner, msgs in [
            ("1f1ee397-719c-6f70-8000-0519d9e352e2", prior, a.rid, safe + a.msgs),
            (prior, None, previous, safe),
        ]:
            rec = _checkpoint(key, previous_key, msgs, thread=a.cid)
            rec.metadata = {"moldy_run_id": str(owner), "moldy_tenant_id": str(OWNER.tenant_id)}
            rec.pending_writes = []
            yield rec

    monkeypatch.setattr(a, "alist", history)
    base = "/api/conversations/" + a.cid
    url = base + "/ag-ui/snapshot?display=true"
    initial = await client.get(url)
    assert unrelated in initial.text and TEXT in initial.text
    assert (await client.delete(f"/api/agents/{target}")).status_code == 204
    for path in (url, base + "/messages", base + "/ag-ui/history-page"):
        check = await client.get(path)
        assert check.status_code == 200 and unrelated in check.text and TEXT not in check.text


@pytest.mark.parametrize("state", ["queued", "applied"])
async def test_ordinary_result_after_unlink(
    db, client, parent, background_work_on, state, monkeypatch
):
    from app.models.conversation import Conversation
    from app.models.conversation_run_steer import ConversationRunSteer
    from app.services.ag_ui_read_access import require_read_run
    from app.services.conversation_run_steers import claim_steers_for_model
    from app.services.returned_turns import withdrawn_result_runs
    from tests.test_async_tasks import _end, _start

    job = await _start(db, parent)
    cid = parent.scope.conversation_id
    if state == "queued":
        await _end(db, parent.run_id)
    await _end(db, job.child_run_id)
    receipt = await results.deliver_result(db, job, OWNER)
    assert receipt
    await db.commit()
    if state == "queued":
        assert receipt.input
        assert await claim_next_input(db, conversation_id=cid, context=OWNER)
        rid = receipt.input.run_id
    else:
        [row] = await claim_steers_for_model(db, conversation_id=cid, run_id=parent.run_id)
        rid = parent.run_id
        steer = await db.get_one(ConversationRunSteer, row.id)
        assert steer.status == "applied" or steer.delivery_started_at
    await db.commit()
    conv = await db.get_one(Conversation, cid)
    assert rid is not None
    assert not await withdrawn_result_runs(db, OWNER, cid)
    assert await require_read_run(db, conversation=conv, context=OWNER, run_id=rid)
    await db.execute(
        delete(AgentSubAgentLink).where(
            AgentSubAgentLink.sub_agent_id == UUID(parent.target.agent_id)
        )
    )
    await db.commit()
    assert await withdrawn_result_runs(db, OWNER, cid) == {rid}
    with pytest.raises(AppError) as denied:
        await require_read_run(db, conversation=conv, context=OWNER, run_id=rid)
    assert denied.value.status == 404


@pytest.mark.parametrize("restored", ["off"], indirect=True)
@pytest.mark.parametrize("action", ["redact", "block"])
async def test_unpublished_company_template_on_saved_turns(client, db, restored, action):
    from tests.test_moldy_result_rules import _require_email_guard

    _, _, _, archive = restored
    raw = "sample@example.invalid"
    archive.msgs[-1].content = raw
    base = f"/api/conversations/{archive.cid}"
    paths = [
        "/ag-ui/snapshot",
        "/ag-ui/snapshot?display=true",
        "/ag-ui/history-page",
        "/messages",
        "/messages?view=export",
    ]
    for path in paths:
        assert raw in (await client.get(base + path)).text
    before = await counts(db)
    await _require_email_guard(db, action)
    for path in paths:
        reply = await client.get(base + path)
        assert raw not in reply.text
        if action == "redact":
            assert reply.status_code == 200 and "이메일" in reply.text
        else:
            assert reply.status_code == 422
    assert before == await counts(db)


@pytest.mark.parametrize("restored", ["off", "mask"], indirect=True)
async def test_return_removed_before_main_selection_and_budget(db, client, restored, monkeypatch):
    from app.agent_runtime.moldy_budget import prepare
    from app.chat_recovery.fence import RunFence, run_fence_scope
    from tests.agent_runtime.test_moldy_budget import prompt

    target, body, q, a = restored
    initial = UUID(body["typed_args"]["instruction_ref"])
    previous = [
        HumanMessage(
            content="일반 질문",
            id=start_message_id(UUID(a.cid), str(initial), "initial", protected=True),
        ),
        AIMessage(content="독립 답변", id=str(new_model_call_id())),
    ]
    next_turn = await followup(db, body)
    current = UUID(next_turn["typed_args"]["instruction_ref"])
    newest = HumanMessage(
        content="오늘 새 질문",
        id=start_message_id(UUID(a.cid), str(current), "next", protected=True),
    )
    assert current != initial
    third = [*previous, *a.msgs, newest]

    async def history(config):
        prior = "1f1ee397-719c-6f70-8000-0519d9e352e1"
        middle = "1f1ee397-719c-6f70-8000-0519d9e352e2"
        for key, preceding, owner, msgs in [
            ("1f1ee397-719c-6f70-8000-0519d9e352e3", middle, current, third),
            (middle, prior, q.run_id, third[:-1]),
            (prior, None, initial, previous),
        ]:
            rec = _checkpoint(key, preceding, msgs, thread=a.cid)
            rec.metadata = {"moldy_run_id": str(owner), "moldy_tenant_id": str(OWNER.tenant_id)}
            rec.pending_writes = []
            yield rec

    monkeypatch.setattr(a, "alist", history)
    fence = RunFence(current, "moldy-eg-e-read", 1, uuid4(), OWNER, UUID(a.cid), contract_version=1)
    source = prompt(third)
    with run_fence_scope(fence):
        assert (await prepare(source)).messages == third
        assert (await client.delete(f"/api/agents/{target}")).status_code == 204
        checked = await prepare(source)
        assert checked.messages == [*previous, newest]
        assert source.messages == third
        assert TEXT not in str(checked.messages)


@pytest.mark.parametrize("restored", ["off", "mask"], indirect=True)
@pytest.mark.parametrize("legacy", [True, False])
async def test_distinct_chat_dependency_and_fresh_output(db, client, restored, monkeypatch, legacy):
    from app.chat_recovery.fence import (
        ExecutionPermissionChanged,
        RunFence,
        authorize_boundary,
        visible_main_messages,
    )
    from app.services.returned_turns import withdrawn_result_runs

    target, body, q, a = restored
    other = await followup(db, body)
    quoted_id = UUID(other["typed_args"]["instruction_ref"])
    quote = await db.get_one(ConversationRun, quoted_id)
    assert not quote.parent_run_id
    if legacy:
        quote.metadata_json = {
            k: v for k, v in (quote.metadata_json or {}).items() if k != "moldy_return_sources"
        }
        await db.commit()
    question = "그 결과를 다시 적어 주세요."
    copied = "요청하신 내용은 " + TEXT
    fresh = "고양이는 포유류입니다."
    turns = [
        (q.run_id, a.msgs),
        (
            quoted_id,
            [
                HumanMessage(
                    content=question,
                    id=start_message_id(UUID(a.cid), str(quoted_id), "quote", protected=True),
                ),
                AIMessage(content=copied, id=str(new_model_call_id())),
            ],
        ),
    ]

    async def history(config):
        ids = [f"1f1ee397-719c-6f70-8000-0519d9e352e{i + 1}" for i in range(len(turns))]
        for i in reversed(range(len(turns))):
            messages = [m for _, rows in turns[: i + 1] for m in rows]
            ck = _checkpoint(ids[i], ids[i - 1] if i else None, messages, thread=a.cid)
            ck.metadata = {
                "moldy_run_id": str(turns[i][0]),
                "moldy_tenant_id": str(OWNER.tenant_id),
            }
            ck.pending_writes = []
            yield ck

    monkeypatch.setattr(a, "alist", history)
    base = f"/api/conversations/{a.cid}"
    url = base + "/ag-ui/snapshot?display=true"
    assert copied in (await client.get(url)).text
    assert (await client.delete(f"/api/agents/{target}")).status_code == 204
    assert await withdrawn_result_runs(db, OWNER, UUID(a.cid)) == {q.run_id, quoted_id}
    used = RunFence(
        quoted_id,
        "moldy-eg-e-quote",
        1,
        uuid4(),
        OWNER,
        UUID(a.cid),
        return_sources=(str(q.run_id),),
    )
    for action in ("model", "publish", "tool"):
        with pytest.raises(ExecutionPermissionChanged):
            await authorize_boundary(db, used, action)
    with pytest.raises(ExecutionPermissionChanged):
        await visible_main_messages(used)
    later = await followup(db, other)
    new_id = UUID(later["typed_args"]["instruction_ref"])
    turns.append(
        (
            new_id,
            [
                HumanMessage(
                    content="고양이는 무슨 동물인가요?",
                    id=start_message_id(UUID(a.cid), str(new_id), "fresh", protected=True),
                ),
                AIMessage(content=fresh, id=str(new_model_call_id())),
            ],
        )
    )
    before = await counts(db)
    for path in (url, base + "/messages", base + "/ag-ui/history-page"):
        result = await client.get(path)
        assert result.status_code == 200
        assert question in result.text and fresh in result.text
        assert TEXT not in result.text
    assert (await client.get(base + "/messages?view=export")).status_code == 404
    permitted = await visible_main_messages(replace(used, run_id=new_id, return_sources=()))
    assert permitted == {m.id for m in turns[-1][1]}
    for search, match in (("열람판", False), ("포유류", True), ("다시 적어", False)):
        response = await client.post(
            "/api/moldy/history",
            json={
                "conversation_id": a.cid,
                "main": body["main"],
                "kind": "history",
                "query": search,
            },
        )
        assert response.status_code == 200 and TEXT not in response.text
        assert (fresh in response.text) == match
        if search == "다시 적어":
            assert question in response.text
    assert before == await counts(db)


@pytest.mark.parametrize("restored", ["off", "mask"], indirect=True)
async def test_fresh_context_rechecks_the_old_result_used_by_the_answer(db, client, restored):
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.returned_turns import returned_turns
    from tests.test_moldy_handover import follow
    from tests.test_moldy_sessions import SESSIONS

    target, body, q, _ = restored
    previous = await db.get_one(ConversationRun, UUID(body["typed_args"]["instruction_ref"]))
    previous.metadata_json = {**previous.metadata_json, "moldy_context_policy": "superseded"}
    await db.commit()
    response = await client.post(SESSIONS, json=follow(body))
    assert response.status_code == 200, response.text
    new = UUID(response.json()["execution_conversation_id"])

    async def next_run():
        admitted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=new,
                root_agent_id=previous.agent_id,
                context=OWNER,
                source="chat",
                input_preview="new",
            ),
        )
        run = await db.get_one(ConversationRun, admitted.run_id)
        await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-handover")
        await transition_run(db, run, "completed")
        await db.commit()
        return run

    after = await next_run()
    assert str(q.run_id) in after.metadata_json["moldy_return_sources"]
    assert not (await returned_turns(db, OWNER, new)).denied
    await db.execute(delete(AgentSubAgentLink).where(AgentSubAgentLink.sub_agent_id == target))
    await db.commit()
    fresh = await next_run()
    access = await returned_turns(db, OWNER, new)
    assert {after.id, q.run_id} <= access.denied
    assert after.id in access.questions and fresh.id not in access.denied
