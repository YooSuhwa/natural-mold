from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.policy import current_web_ingress_policy
from app.conversation_runs.site import RUN_JOB
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.jobs.worker import Worker
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.job import JobWorker
from app.models.web_change_receipt import WebChangeReceipt
from app.schemas.conversation_gate import ConversationGateConfig
from app.services.ag_ui_start_input import start_message_id
from tests.authz.g03_support import ag_ui_run_input
from tests.conftest import TestSession
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_steer_routes import enabled as enabled
from tests.test_chat_steer_routes import steer_envelope, steer_receipt
from tests.test_conversation_gate_web_input_shapes import _endpoint, _publish_policy
from tests.test_conversation_gate_web_input_shapes import draft as draft
from tests.test_conversation_inbox import OWNER, _run

pytestmark = pytest.mark.usefixtures("enabled", "detached_reader")
MARKER = "synthetic@example.invalid"


async def _seed(client: AsyncClient, db: AsyncSession, cid: UUID) -> tuple[UUID, UUID]:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    run = await _run(db, cid)
    policy = await current_web_ingress_policy(db, OWNER.tenant_id)
    run.metadata_json = {**(run.metadata_json or {}), ADMISSION_METADATA_KEY: policy.to_snapshot()}
    await db.commit()
    response = await client.post(
        _endpoint(cid),
        json=ag_ui_run_input(
            cid,
            runId="queue-test",
            messages=[{"id": "first", "role": "user", "content": "safe"}],
            forwardedProps={"moldy": {"operation": "send", "strategy": "enqueue"}},
        ),
    )
    assert response.status_code == 200, response.text
    item = await db.scalar(
        select(ConversationRunInput).where(ConversationRunInput.status == "pending")
    )
    assert item
    return run.id, item.id


def edit(key: UUID, item: UUID, text: str) -> dict[str, object]:
    return {
        "action_id": str(key),
        "expected_revision": 1,
        "input": {"messages": [{"id": str(item), "role": "user", "content": text}]},
    }


async def test_edit_and_apply_once(
    client: AsyncClient, db: AsyncSession, draft: Conversation
) -> None:
    cid = draft.id
    run, item = await _seed(client, db, cid)
    url = f"/api/conversations/{cid}/run-inputs/{item}"
    key = uuid4()
    request = edit(key, item, MARKER)
    for _ in range(2):
        response = await client.patch(url, json=request)
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == 2
        assert MARKER not in response.text
    for request in (edit(key, item, "another@example.invalid"), edit(uuid4(), item, "stale")):
        assert (await client.patch(url, json=request)).status_code == 409
    transfer = {"action_id": str(uuid4()), "expected_revision": 2, "target_run_id": str(run)}
    for _ in range(2):
        response = await client.post(url + "/promote", json=transfer)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "canceled"
    (steer,) = (await db.scalars(select(ConversationRunSteer))).all()
    assert steer.run_id == run and MARKER not in steer.text
    assert len((await db.scalars(select(WebChangeReceipt))).all()) == 2


async def test_room_cannot_replay_or_extend_a_private_web_change(
    client: AsyncClient, db: AsyncSession, draft: Conversation
) -> None:
    from app.models.conversation_run import ConversationRun

    cid = draft.id
    run, item = await _seed(client, db, cid)
    url = f"/api/conversations/{cid}/run-inputs/{item}"
    request = edit(uuid4(), item, MARKER)
    accepted = await client.patch(url, json=request)
    assert accepted.status_code == 200 and accepted.json()["revision"] == 2
    before = await db.get_one(ConversationRunInput, item, populate_existing=True)
    receipt_id = before.web_change_id
    assert receipt_id is not None
    draft.source = "room"
    await db.commit()

    replay = await client.patch(url, json=request)
    steer = await client.post(_endpoint(cid), json=steer_envelope(cid, run, text=MARKER))
    for response in (replay, steer):
        assert response.status_code == 404 and MARKER not in response.text
    for target in ("target_run_id", "expected_predecessor_run_id"):
        transfer = {"action_id": str(uuid4()), "expected_revision": 2, target: str(run)}
        refused = await client.post(url + "/promote", json=transfer)
        assert refused.status_code == 404
    after = await db.get_one(ConversationRunInput, item, populate_existing=True)
    assert after.status == "pending" and after.revision == 2
    assert after.web_change_id == receipt_id
    assert (await db.scalars(select(WebChangeReceipt.action_id))).all() == [receipt_id]
    assert not await db.scalar(select(ConversationRunSteer))
    active = await db.get_one(ConversationRun, run, populate_existing=True)
    assert active.is_active and not active.cancel_requested_at


async def test_steer_replay_and_block(
    client: AsyncClient, db: AsyncSession, draft: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = draft.id
    run, _ = await _seed(client, db, cid)
    key = uuid4()
    ids = set()
    for _ in range(2):
        response = await client.post(
            _endpoint(cid), json=steer_envelope(cid, run, key=key, text=MARKER)
        )
        assert response.status_code == 200, response.text
        assert MARKER not in response.text
        ids.add(steer_receipt(response)["id"])
    assert len(ids) == 1
    conflict = await client.post(
        _endpoint(cid), json=steer_envelope(cid, run, key=key, text="another@example.invalid")
    )
    assert conflict.status_code == 409
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", on_detection="block"))
    blocked = await client.post(_endpoint(cid), json=steer_envelope(cid, run, text=MARKER))
    assert blocked.status_code == 422 and MARKER not in blocked.text
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    held = await client.post(_endpoint(cid), json=steer_envelope(cid, run, text="hold"))
    assert held.status_code == 503
    assert len((await db.scalars(select(ConversationRunSteer))).all()) == 1


async def test_staged_change_is_rechecked_before_the_model(
    client: AsyncClient, db: AsyncSession, draft: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.model_input_receipt import text_digest
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.services.conversation_run_steers import claim_steers_for_model, verify_staged_steers

    cid = draft.id
    run, _ = await _seed(client, db, cid)
    response = await client.post(_endpoint(cid), json=steer_envelope(cid, run, text=MARKER))
    assert response.status_code == 200 and MARKER not in response.text

    async def verify(digest: str) -> None:
        await verify_staged_steers(
            db, conversation_id=cid, run_id=run, staged={sid: (expected, digest)}
        )

    monkeypatch.setattr(settings, "chat_steer_enabled", False)
    assert not await claim_steers_for_model(db, conversation_id=cid, run_id=run)
    await db.rollback()
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    (row,) = await claim_steers_for_model(db, conversation_id=cid, run_id=run)
    sid = row.id
    assert row.text == "[이메일]"
    expected = text_digest(row.text)
    await db.commit()
    await verify(expected)
    await db.rollback()
    with pytest.raises(GateRejected) as mismatch:
        await verify(text_digest("replacement"))
    assert mismatch.value.reason == GateReason.INVALID_ADMISSION
    await db.rollback()
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", on_detection="block"))
    with pytest.raises(GateRejected) as stale:
        await verify(expected)
    assert stale.value.reason == GateReason.STALE_POLICY


async def test_work_steer_and_receipt_rollback_together(
    client: AsyncClient, db: AsyncSession, draft: Conversation
) -> None:
    from dataclasses import replace

    from fastapi import HTTPException

    from app.conversation_gate.web_changes import Change, CheckedChange, WorkAddress, prepare_change
    from app.services.conversation_run_steers import accept_checked_steer

    cid = draft.id
    run, _ = await _seed(client, db, cid)
    work = WorkAddress(cid, 1, 2, None, uuid4(), uuid4(), 4, 3, cid, run)
    change = Change("steer", cid, uuid4(), run_id=run, work=work)

    async def resolve() -> WorkAddress:
        assert db.in_transaction()
        return live

    live = replace(work, instruction_revision=4)
    with pytest.raises(HTTPException) as conflict:
        await prepare_change(db, OWNER, change, text=MARKER, lock_work=resolve)
    assert conflict.value.status_code == 409
    await db.rollback()
    live = work
    checked = await prepare_change(db, OWNER, change, text=MARKER, lock_work=resolve)
    assert isinstance(checked, CheckedChange)
    row = await accept_checked_steer(db, OWNER, checked)
    assert row.text == "[이메일]" and await db.scalar(select(WebChangeReceipt))
    await db.rollback()
    assert not await db.scalar(select(WebChangeReceipt))
    assert not await db.scalar(select(ConversationRunSteer))


async def test_rejected_promotion_preserves_predecessor_and_revision(
    client: AsyncClient, db: AsyncSession, draft: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.conversation_run import ConversationRun
    from app.security import key_provider

    cid = draft.id
    run, item = await _seed(client, db, cid)
    url = f"/api/conversations/{cid}/run-inputs/{item}/promote"
    request = {
        "action_id": str(uuid4()),
        "expected_revision": 1,
        "expected_predecessor_run_id": None,
    }
    assert (await client.post(url, json=request)).status_code == 409
    request["expected_predecessor_run_id"] = str(run)
    with monkeypatch.context() as stopped:
        stopped.setattr(key_provider, "get_keys", lambda: [])
        assert (await client.post(url, json=request)).status_code == 503
    assert not await db.scalar(select(WebChangeReceipt))
    row = await db.get(ConversationRunInput, item, populate_existing=True)
    previous = await db.get(ConversationRun, run, populate_existing=True)
    assert previous and not previous.cancel_requested_at and previous.is_active
    assert row and row.status == "pending" and row.revision == 1
    for _ in range(2):
        accepted = await client.post(url, json=request)
        assert accepted.status_code == 200
        assert accepted.json()["revision"] == 2
    assert len((await db.scalars(select(WebChangeReceipt))).all()) == 1


@contextmanager
def _legacy_steer_id() -> Iterator[None]:
    from sqlalchemy import event

    def fixed_id(mapper: object, connection: object, target: ConversationRunSteer) -> None:
        target.id = UUID(int=22, version=4)

    event.listen(ConversationRunSteer, "before_insert", fixed_id)
    try:
        yield
    finally:
        event.remove(ConversationRunSteer, "before_insert", fixed_id)


async def test_actual_protected_graph_delivers_masked_instruction_once(
    client: AsyncClient, db: AsyncSession, draft: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime import chat_steer_middleware as steer
    from app.agent_runtime.chat_steer_checkpoint import confirmed_steer_ids
    from app.agent_runtime.chat_steer_model_delivery import steer_message_id
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
    from app.conversation_gate.history_ids import historical_input_scope
    from app.services.ag_ui_history_input_ids import is_receipted_input
    from app.services.conversation_run_steers import CONVERSATION_STEERS
    from app.tenancy.checkpoint_audit import run_configurable
    from tests.sqlite_test_engine import TestSession
    from tests.test_conversation_gate_model import _build_agent, _RecordingModel

    monkeypatch.setattr(steer, "tenant_session", lambda _: TestSession())
    cid = draft.id
    run, _ = await _seed(client, db, cid)
    with _legacy_steer_id():
        response = await client.post(_endpoint(cid), json=steer_envelope(cid, run, text=MARKER))
    assert response.status_code == 200
    sid = UUID(steer_receipt(response)["id"])
    policy = await current_web_ingress_policy(db, OWNER.tenant_id)
    await db.rollback()
    model = _RecordingModel(responses=[AIMessage(content="answer")])
    verified: set[UUID] = set()

    async def prove(ident: UUID) -> bool:
        async with TestSession() as reader:
            if await is_receipted_input(reader, OWNER, cid, ident):
                verified.add(ident)
                return True
            return False

    store = InMemorySaver()
    saver = ProtectedCheckpointSaver(store, policy, thread_id=str(cid), run_id=str(run))
    graph = _build_agent(
        model,
        [],
        "System",
        middleware=[steer.RunSteerMiddleware(CONVERSATION_STEERS)],
        conversation_gate=policy,
        checkpointer=saver,
    )
    saver.bind_graph(graph)
    root_id = start_message_id(cid, "web-run", "web-input", protected=True)
    with historical_input_scope(prove, tenant_id=OWNER.tenant_id):
        await graph.ainvoke(
            {"messages": [HumanMessage(content="compare suppliers", id=root_id)]},
            {"configurable": run_configurable(str(cid), run, OWNER.tenant_id)},
            durability="sync",
        )
    assert verified == {UUID(steer_message_id(sid))}
    assert MARKER not in repr((store.writes, store.blobs, store.storage, model.seen))
    assert len(model.seen) == 1
    assert [m.text for m in model.seen[0] if isinstance(m, HumanMessage)] == [
        "compare suppliers",
        "[이메일]",
    ]
    assert await confirmed_steer_ids(cid, run, [sid], saver=store, tenant_id=OWNER.tenant_id) == {
        sid
    }


async def test_exhausted_steer_ids_leave_no_delivery_and_allow_the_same_request(
    client: AsyncClient, db: AsyncSession, draft: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_gate import runtime_ids

    cid = draft.id
    run, _ = await _seed(client, db, cid)
    request = steer_envelope(cid, run, key=uuid4(), text=MARKER)
    with monkeypatch.context() as collision:
        collision.setattr(runtime_ids, "uuid4", lambda: UUID(int=22, version=4))
        refused = await client.post(_endpoint(cid), json=request)
        assert refused.status_code == 422 and MARKER not in refused.text
        assert "CONVERSATION_GATE_LIMIT_EXCEEDED" in refused.text
    assert not await db.scalar(select(ConversationRunSteer))
    assert not await db.scalar(select(WebChangeReceipt))
    await db.rollback()
    for _ in range(2):
        accepted = await client.post(_endpoint(cid), json=request)
        assert accepted.status_code == 200 and MARKER not in accepted.text
    (row,) = (await db.scalars(select(ConversationRunSteer))).all()
    assert row.text == "[이메일]"
    assert (await db.scalars(select(WebChangeReceipt.steer_id))).all() == [row.id]


async def test_steer_ids_require_an_owned_claim_before_runtime_id_disambiguation(
    client: AsyncClient, db: AsyncSession, draft: Conversation
) -> None:
    from dataclasses import replace

    from app.agent_runtime.chat_steer_model_delivery import steer_message_id
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.history_ids import checked_history_input_id, historical_input_scope
    from app.services.ag_ui_history_input_ids import is_receipted_input
    from app.services.conversation_run_steers import claim_steers_for_model

    cid = draft.id
    run, _ = await _seed(client, db, cid)

    with _legacy_steer_id():
        response = await client.post(_endpoint(cid), json=steer_envelope(cid, run, text=MARKER))
    sid = UUID(steer_receipt(response)["id"])
    mid = UUID(steer_message_id(sid))
    policy = await current_web_ingress_policy(db, OWNER.tenant_id)

    async def prove(value: UUID) -> bool:
        return await is_receipted_input(db, OWNER, cid, value)

    with historical_input_scope(prove, tenant_id=OWNER.tenant_id), pytest.raises(GateRejected):
        await checked_history_input_id(policy, str(mid), direction="ingress")
    assert not await is_receipted_input(db, OWNER, cid, mid)
    await claim_steers_for_model(db, conversation_id=cid, run_id=run)
    await db.commit()
    assert await is_receipted_input(db, OWNER, cid, mid)
    with historical_input_scope(prove, tenant_id=OWNER.tenant_id):
        with pytest.raises(GateRejected):
            await checked_history_input_id(
                policy, "6fd95fcf-c624-485f-aa52-acef6db709f4", direction="ingress"
            )
        assert await checked_history_input_id(policy, str(mid), direction="ingress") == str(mid)
    assert not await is_receipted_input(db, replace(OWNER, org_id=uuid4()), cid, mid)
    assert not await is_receipted_input(db, OWNER, uuid4(), mid)
    assert not await is_receipted_input(db, OWNER, cid, UUID(steer_message_id(uuid4())))


@pytest.mark.parametrize("strengthened", [False, True])
async def test_work_steer_on_an_explicitly_disabled_policy_requires_unchanged_policy(
    db: AsyncSession, draft: Conversation, strengthened: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.conversation_gate.web_changes import Change, CheckedChange, WorkAddress, prepare_change
    from app.services.conversation_run_steers import accept_checked_steer, claim_steers_for_model

    cid = draft.id
    await _publish_policy(db, ConversationGateConfig(web_mode="off"))
    run = (await _run(db, cid)).id
    work = WorkAddress(cid, 1, 2, None, uuid4(), uuid4(), 4, 3, cid, run)
    change = Change("steer", cid, uuid4(), run_id=run, work=work)

    async def resolve() -> WorkAddress:
        return work

    with monkeypatch.context() as stopped:
        stopped.setattr(settings, "conversation_gate_web_enabled", False)
        with pytest.raises(GateRejected) as rejection:
            await prepare_change(db, OWNER, change, text=MARKER, lock_work=resolve)
        assert rejection.value.reason == GateReason.ROLLOUT_PAUSED
    assert not await db.scalar(select(WebChangeReceipt))
    assert not await db.scalar(select(ConversationRunSteer))
    await db.rollback()
    checked = await prepare_change(db, OWNER, change, text=MARKER, lock_work=resolve)
    assert isinstance(checked, CheckedChange)
    row = await accept_checked_steer(db, OWNER, checked)
    assert row.text == MARKER
    await db.commit()
    if strengthened:
        await _publish_policy(db, ConversationGateConfig(web_mode="enforce", on_detection="block"))
    claimed = await claim_steers_for_model(db, conversation_id=cid, run_id=run)
    assert [item.id for item in claimed] == ([] if strengthened else [row.id])


async def test_lost_apply_response_replays_across_key_rotation_and_worker_recovery(
    client: AsyncClient, db: AsyncSession, draft: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from secrets import token_hex

    from httpx import ReadError, Response

    from app.security import key_provider
    from app.security.cipher import CipherKey
    from app.services.conversation_run_steers import claim_steers_for_model

    old, new = CipherKey.from_hex(token_hex(32)), CipherKey.from_hex(token_hex(32))
    monkeypatch.setattr(key_provider, "get_keys", lambda: [old])
    cid = draft.id
    run, item = await _seed(client, db, cid)
    url = f"/api/conversations/{cid}/run-inputs/{item}/promote"
    request = {"action_id": str(uuid4()), "expected_revision": 1, "target_run_id": str(run)}

    async def disconnect(response: Response) -> None:
        assert response.status_code == 200
        await response.aclose()
        raise ReadError("Connection closed before reading the receipt")

    client.event_hooks["response"].append(disconnect)
    try:
        with pytest.raises(ReadError):
            await client.post(url, json=request)
    finally:
        client.event_hooks["response"].remove(disconnect)
    (sid,) = (await db.scalars(select(ConversationRunSteer.id))).all()
    monkeypatch.setattr(key_provider, "get_keys", lambda: [new])
    assert (await client.post(url, json=request)).status_code == 503
    assert not await claim_steers_for_model(db, conversation_id=cid, run_id=run)
    await db.rollback()
    monkeypatch.setattr(key_provider, "get_keys", lambda: [new, old])
    replay = await client.post(url, json=request)
    assert replay.status_code == 200 and replay.json()["status"] == "canceled"
    assert (await db.scalars(select(WebChangeReceipt.steer_id))).all() == [sid]
    (claimed,) = await claim_steers_for_model(db, conversation_id=cid, run_id=run)
    assert claimed.id == sid
    await db.commit()
    assert not await claim_steers_for_model(db, conversation_id=cid, run_id=run)


@pytest.mark.parametrize(
    ("suffix", "safe_suffix"),
    [
        ("", ""),
        (" 자료만 사용해 주세요.", " 자료만 사용해 주세요."),
        (" 제 이름은 정원입니다.", " 제 이름은 [이름]입니다."),
        (". 이름은 김서윤입니다.", ". 이름은 [이름]입니다."),
        (" 파란구슬 한 단어만 적어 줘.", " 파란구슬 한 단어만 적어 줘."),
    ],
)
@pytest.mark.parametrize("route", ["steer", "edit_apply"])
async def test_only_masked_web_text_reaches_the_model_tool_and_reopened_views(
    client: AsyncClient,
    db: AsyncSession,
    draft: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    route: str,
    suffix: str,
    safe_suffix: str,
) -> None:
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime import chat_steer_middleware as steer
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
    from app.services.conversation_run_steers import CONVERSATION_STEERS
    from app.tenancy.checkpoint_audit import run_configurable
    from tests.sqlite_test_engine import TestSession
    from tests.test_conversation_gate_model import _build_agent, _RecordingModel

    monkeypatch.setattr(steer, "tenant_session", lambda _: TestSession())
    cid = draft.id
    run, item = await _seed(client, db, cid)
    root = f"/api/conversations/{cid}"
    request = MARKER + suffix
    expected = "[이메일]" + safe_suffix
    if route == "edit_apply":
        url = f"{root}/run-inputs/{item}"
        edited = await client.patch(url, json=edit(uuid4(), item, request))
        assert edited.status_code == 200 and MARKER not in edited.text
        assert edited.json()["input_payload"]["messages"][0]["content"] == expected
        stored = await db.get_one(ConversationRunInput, item, populate_existing=True)
        assert stored.input_payload == edited.json()["input_payload"]
        response = await client.post(
            url + "/promote",
            json={"action_id": str(uuid4()), "expected_revision": 2, "target_run_id": str(run)},
        )
    else:
        response = await client.post(_endpoint(cid), json=steer_envelope(cid, run, text=request))
    assert response.status_code == 200 and MARKER not in response.text
    queued = await db.get_one(ConversationRunInput, item, populate_existing=True)
    assert MARKER not in repr(queued.input_payload)
    (row,) = (await db.scalars(select(ConversationRunSteer))).all()
    assert row.text == expected
    for receipt in await db.scalars(select(WebChangeReceipt)):
        assert MARKER not in repr(vars(receipt))
        assert "정원" not in repr(vars(receipt))
    policy = await current_web_ingress_policy(db, OWNER.tenant_id)
    await db.rollback()

    invoked: list[str] = []

    @tool
    def record(text: str) -> str:
        """Record a local argument."""
        invoked.append(text)
        return "done"

    model = _RecordingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"id": "record-one", "name": "record", "args": {"text": MARKER}}],
            ),
            AIMessage(content="done"),
        ]
    )
    store = InMemorySaver()
    saver = ProtectedCheckpointSaver(store, policy, thread_id=str(cid), run_id=str(run))
    graph = _build_agent(
        model,
        [record],
        "System",
        middleware=[steer.RunSteerMiddleware(CONVERSATION_STEERS)],
        conversation_gate=policy,
        checkpointer=saver,
    )
    saver.bind_graph(graph)
    root_id = start_message_id(cid, "web-run", "web-input", protected=True)
    result = await graph.ainvoke(
        {"messages": [HumanMessage(content="compare suppliers", id=root_id)]},
        {"configurable": run_configurable(str(cid), run, OWNER.tenant_id)},
        durability="sync",
    )
    assert len(model.seen) == 2
    assert [m.text for m in model.seen[0] if isinstance(m, HumanMessage)] == [
        "compare suppliers",
        expected,
    ]
    assert invoked == ["[이메일]"]
    for value in (model.seen, result, store.writes, store.blobs, store.storage):
        assert MARKER not in repr(value)
        assert "정원" not in repr(value)
    for path in ("steers", f"runs/{run}/steers", "run-inputs"):
        read = await client.get(f"{root}/{path}")
        assert read.status_code == 200 and MARKER not in read.text
        assert "정원" not in read.text
        assert read.headers["cache-control"] == "no-store"
    assert MARKER not in caplog.text
    assert "정원" not in caplog.text


@pytest.mark.parametrize("reason", ["block", "detector", "old_worker", "paused", "steer_off"])
async def test_refused_change_keeps_original_queue_and_can_retry_after_recovery(
    client: AsyncClient,
    db: AsyncSession,
    draft: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reason: str,
) -> None:
    from app.models.conversation_run import ConversationRun
    from app.services.conversation_run_steers import claim_steers_for_model

    cid = draft.id
    run, item = await _seed(client, db, cid)
    request = steer_envelope(cid, run, key=uuid4(), text=MARKER)
    url = f"/api/conversations/{cid}/run-inputs/{item}"
    patch = edit(uuid4(), item, MARKER)
    status = {"block": 422, "steer_off": 404}.get(reason, 503)
    with monkeypatch.context() as options:
        if reason == "block":
            await _publish_policy(
                db, ConversationGateConfig(web_mode="enforce", on_detection="block")
            )
        elif reason == "detector":
            await _publish_policy(
                db, ConversationGateConfig(web_mode="enforce", required_detector="kr_model")
            )
        elif reason == "old_worker":
            await Worker(worker_id="old", maker=TestSession, types=(RUN_JOB,))._beat_worker()
        else:
            flag = "conversation_gate_web_enabled" if reason == "paused" else "chat_steer_enabled"
            options.setattr(settings, flag, False)
        rejected = await client.post(_endpoint(cid), json=request)
        assert rejected.status_code == status and MARKER not in rejected.text
        if reason != "steer_off":
            refused = await client.patch(url, json=patch)
            assert refused.status_code == status and MARKER not in refused.text
        row = await db.get_one(ConversationRunInput, item, populate_existing=True)
        active = await db.get_one(ConversationRun, run, populate_existing=True)
        assert row.revision == 1 and row.status == "pending" and not row.web_change_id
        assert "safe" in repr(row.input_payload) and MARKER not in repr(row.input_payload)
        assert active.is_active and not active.cancel_requested_at
        assert (await db.scalars(select(ConversationRun.id))).all() == [run]
        assert not await db.scalar(select(WebChangeReceipt))
        assert not await db.scalar(select(ConversationRunSteer))
        assert not await claim_steers_for_model(db, conversation_id=cid, run_id=run)
        assert MARKER not in caplog.text
        await db.rollback()
    await db.execute(delete(JobWorker))
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    retried = await client.post(_endpoint(cid), json=request)
    assert retried.status_code == 200 and MARKER not in retried.text
    edited = await client.patch(url, json=patch)
    assert (
        edited.status_code == 200 and edited.json()["revision"] == 2 and MARKER not in edited.text
    )


async def test_reordering_and_removing_another_item_preserve_the_edited_admission(
    client: AsyncClient, db: AsyncSession, draft: Conversation
) -> None:
    from app.guardrails.pinning import queue_admission_policy

    cid = draft.id
    _, retained = await _seed(client, db, cid)
    root = f"/api/conversations/{cid}/run-inputs"
    response = await client.post(
        _endpoint(cid),
        json=ag_ui_run_input(
            cid,
            runId="other-queued-item",
            messages=[{"id": "other", "role": "user", "content": "second"}],
            forwardedProps={"moldy": {"operation": "send", "strategy": "enqueue"}},
        ),
    )
    assert response.status_code == 200
    other = await db.scalar(
        select(ConversationRunInput.id).where(
            ConversationRunInput.conversation_id == cid,
            ConversationRunInput.id != retained,
            ConversationRunInput.status == "pending",
        )
    )
    assert other
    action = uuid4()
    changed = await client.patch(f"{root}/{retained}", json=edit(action, retained, MARKER))
    assert changed.status_code == 200 and changed.json()["revision"] == 2
    order = {
        "ordered_input_ids": [str(other), str(retained)],
        "expected_revisions": {str(other): 1, str(retained): 2},
    }
    reordered = await client.post(f"{root}/reorder", json=order)
    assert reordered.status_code == 200 and MARKER not in reordered.text
    assert [row["id"] for row in reordered.json()] == order["ordered_input_ids"]
    assert (await client.post(f"{root}/reorder", json=order)).status_code == 409
    deleted = await client.delete(f"{root}/{other}", params={"expected_revision": 2})
    assert deleted.status_code == 200 and deleted.json()["status"] == "canceled"
    current = await db.get_one(ConversationRunInput, retained, populate_existing=True)
    assert current.status == "pending" and current.revision == 3
    assert current.web_change_id == action and current.input_payload == {
        "messages": [{"id": str(retained), "role": "user", "content": "[이메일]"}]
    }
    assert await queue_admission_policy(db, current, OWNER, conversation_source="ui")
    (receipt,) = (await db.scalars(select(WebChangeReceipt))).all()
    assert receipt.action_id == action and receipt.revision == 2


@pytest.mark.parametrize("already_staged", [False, True])
async def test_policy_publication_holds_an_unchecked_web_instruction_until_off_again(
    client: AsyncClient, db: AsyncSession, draft: Conversation, already_staged: bool
) -> None:
    from app.agent_runtime.model_input_receipt import text_digest
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.services.conversation_run_steers import claim_steers_for_model, verify_staged_steers

    cid = draft.id
    off = ConversationGateConfig(web_mode="off")
    await _publish_policy(db, off)
    rid = (await _run(db, cid)).id
    response = await client.post(_endpoint(cid), json=steer_envelope(cid, rid, text=MARKER))
    assert response.status_code == 200
    sid = UUID(steer_receipt(response)["id"])
    row = await db.get_one(ConversationRunSteer, sid)
    assert row.web_change_id is None and row.text == MARKER
    digest = text_digest(MARKER)

    async def claim() -> list[ConversationRunSteer]:
        return await claim_steers_for_model(db, conversation_id=cid, run_id=rid)

    async def dispatch() -> None:
        await verify_staged_steers(
            db, conversation_id=cid, run_id=rid, staged={sid: (digest, digest)}
        )

    if already_staged:
        assert [item.id for item in await claim()] == [sid]
        await db.commit()
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", on_detection="block"))
    read = await client.get(f"/api/conversations/{cid}/steers")
    assert read.status_code == 200 and MARKER not in read.text
    if already_staged:
        with pytest.raises(GateRejected) as denied:
            await dispatch()
        assert denied.value.reason == GateReason.ROLLOUT_PAUSED
    else:
        assert not await claim()
    await db.rollback()
    held = await db.get_one(ConversationRunSteer, sid)
    assert held.status == "pending" and (held.delivery_started_at is not None) == already_staged
    await _publish_policy(db, off)
    if not already_staged:
        assert [item.id for item in await claim()] == [sid]
        await db.commit()
    await dispatch()
    assert not await claim()


async def test_checked_change_pins_off_when_the_target_run_has_no_policy_snapshot(
    db: AsyncSession, draft: Conversation
) -> None:
    from app.conversation_gate.web_changes import Change, _basis
    from app.guardrails.pinning import admission_policy_for_run

    cid = draft.id
    await _publish_policy(db, ConversationGateConfig(web_mode="off"))
    run = await _run(db, cid)
    assert admission_policy_for_run(run.metadata_json, OWNER.tenant_id) is None
    change = Change("steer", cid, uuid4(), run_id=run.id)
    basis = await _basis(db, OWNER, change, draft, None, run)
    assert basis.current.mode == "off"
    assert basis.target == basis.current


@pytest.mark.parametrize("published_before_completion", [False, True])
async def test_rolled_over_instruction_cannot_start_after_web_protection_is_enabled(
    client: AsyncClient,
    db: AsyncSession,
    draft: Conversation,
    published_before_completion: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langgraph.checkpoint.memory import InMemorySaver

    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.guardrails.pinning import queue_admission_policy
    from app.services.conversation_run_queue_service import claim_next_input, resume_queue
    from app.services.conversation_run_state import transition_run
    from app.services.conversation_run_steer_rollover import reconcile_terminal_steers
    from tests.test_chat_steer_branch import _checkpoint

    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    cid = draft.id
    off = ConversationGateConfig(web_mode="off")
    enforced = ConversationGateConfig(web_mode="enforce", on_detection="block")
    await _publish_policy(db, off)
    run = await _run(db, cid)
    rid = run.id
    response = await client.post(_endpoint(cid), json=steer_envelope(cid, rid, text=MARKER))
    assert response.status_code == 200
    sid = UUID(steer_receipt(response)["id"])
    if published_before_completion:
        await _publish_policy(db, enforced)
    await _checkpoint(saver, run)
    await transition_run(db, run, "completed")
    await db.commit()
    await reconcile_terminal_steers(db, conversation_id=cid, run_id=rid, context=OWNER)
    await db.commit()
    row = await db.get_one(ConversationRunSteer, sid, populate_existing=True)
    assert row.status == "queued" and row.queued_input_id
    if not published_before_completion:
        await _publish_policy(db, enforced)
    assert await claim_next_input(db, context=OWNER, conversation_id=cid) is None
    queued = await db.get_one(ConversationRunInput, row.queued_input_id, populate_existing=True)
    assert queued.status == "pending" and queued.run_id is None
    await db.refresh(draft)
    assert draft.queue_paused

    await _publish_policy(db, off)
    await resume_queue(db, conversation_id=cid, context=OWNER)
    await db.commit()
    claimed = await claim_next_input(db, context=OWNER, conversation_id=cid)
    assert claimed and claimed.input.id == queued.id
    await db.commit()
    await _publish_policy(db, enforced)
    with pytest.raises(GateRejected) as denied:
        await queue_admission_policy(db, claimed.input, OWNER, conversation_source=draft.source)
    assert denied.value.reason == GateReason.ROLLOUT_PAUSED
