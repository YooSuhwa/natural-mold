from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.models.agent import Agent
from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyStep, MoldyWork
from tests.test_ag_ui_command_http import _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_admission import seed_main


@pytest.fixture
async def selection(db, client):
    ctx, body = await seed_main(db)
    model = await db.scalar(select(Agent.model_id))
    db.add_all(
        [
            Agent(
                model_id=model,
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                name="리서처",
                description="기술 동향 조사",
                opener_questions=["주간 기술 보고서를 작성해 줘"],
                system_prompt="sensitive",
            )
            for _ in range(2)
        ]
    )
    await db.commit()
    found = await client.post(
        "/api/moldy/candidates/search", json={"trigger": "@", "kinds": ["agent"], "query": "리서처"}
    )
    assert found.status_code == 200
    targets = found.json()["items"]
    assert len(targets) == 2
    refs = {
        "version": 1,
        "bindings": [
            {
                "key": "a",
                "kind": "agent",
                "id": targets[0]["id"],
                "revision": targets[0]["revision"],
            }
        ],
        "segments": [
            {"text": "이 일은 "},
            {"ref": "a", "display": "@리서처"},
            {"text": "에게 물을까요?"},
        ],
    }
    body["messages"][0]["content"] = "이 일은 @리서처에게 물을까요?"
    body["forwardedProps"]["moldy"]["composerRefs"] = refs
    return ctx, body, targets, refs


async def test_bound_target_preserves_identity_on_replay_and_rechecks_authority(
    db, client, detached_reader, selection
):
    ctx, body, targets, refs = selection
    endpoint = _endpoint(ctx.execution_conversation_id)
    response = await client.post(endpoint, json=body)
    assert response.status_code == 200, response.text
    assert (await client.post(endpoint, json=body)).status_code == 200
    assert (await db.scalars(select(MoldyStep.source_ref))).one() == UUID(targets[0]["id"])
    assert (await db.scalars(select(MoldyWork.operation))).one() == "chat.selection"
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 1
    refs["bindings"][0].update(id=targets[1]["id"], revision=targets[1]["revision"])
    assert (await client.post(endpoint, json=body)).status_code == 409
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 1


@pytest.mark.parametrize(
    ("problem", "status"),
    [
        ("forged-display", 422),
        ("text", 422),
        ("unknown", 422),
        ("duplicate-key", 422),
        ("stale", 409),
        ("gone", 404),
        ("unbound", 422),
        ("overflow", 422),
        ("version", 422),
        ("bad-index", 422),
    ],
)
async def test_selection_fails_closed(db, client, detached_reader, selection, problem, status):
    ctx, body, targets, refs = selection
    binding = refs["bindings"][0]
    if problem == "forged-display":
        refs["segments"][1]["display"] = "@다른 이름"
        body["messages"][0]["content"] = "이 일은 @다른 이름에게 물을까요?"
    if problem == "text":
        body["messages"][0]["content"] += "!"
    if problem == "unknown":
        binding["intent"] = "execute"
    if problem == "duplicate-key":
        refs["bindings"].append(binding)
    if problem == "stale":
        binding["revision"] = "previous"
    if problem == "gone":
        binding["id"] = str(uuid4())
    if problem == "unbound":
        refs["segments"][1] = {"text": "@리서처"}
    if problem == "overflow":
        for i in range(8):
            key = "b" + str(i)
            refs["bindings"].append({**binding, "id": str(uuid4()), "key": key})
            refs["segments"].append({"ref": key, "display": "@리서처"})
            body["messages"][0]["content"] += "@리서처"
    if problem == "version":
        refs["version"] = True
    if problem == "bad-index":
        refs["segments"][1] = {"display": "@리서처", "resourceIndex": 0}
    assert (
        await client.post(_endpoint(ctx.execution_conversation_id), json=body)
    ).status_code == status
    for model in (MoldyWork, MoldyStep, ConversationRunInput):
        assert await db.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize("change", ["archive", "revision", "generation", "intact"])
async def test_available_selections_are_ordered_and_revalidated_before_delivery(
    db, client, selection, detached_reader, change
):
    from datetime import UTC, datetime

    from app.authz.org_context import OrgContext
    from app.exceptions import AppError
    from app.services.ag_ui_queue_edit import validate_ag_ui_queue_delivery
    from app.services.moldy_selections import selected

    main, body, targets, refs = selection
    refs["bindings"].append(
        {"key": "b", "kind": "agent", "id": targets[1]["id"], "revision": targets[1]["revision"]}
    )
    refs["segments"].extend(
        [{"ref": "b", "display": "@리서처"}, {"text": " "}, {"ref": "a", "display": "@리서처"}]
    )
    body["messages"][0]["content"] += "@리서처 @리서처"
    cid = main.execution_conversation_id
    endpoint = _endpoint(cid)
    assert (await client.post(endpoint, json=body)).status_code == 200
    ctx = OrgContext(main.org_id, main.tenant_id, main.user_id)
    row = (await db.scalars(select(ConversationRunInput))).one()
    assert "composerRefs" not in str(row.input_payload)
    items = await selected(db, ctx, cid, row.id)
    assert [item["id"] for item in items] == [targets[i]["id"] for i in (0, 1, 0)]
    assert [item["position"] for item in items] == [1, 3, 5]
    agent = await db.get_one(Agent, UUID(targets[0]["id"]))
    if change == "archive":
        agent.archived_at = datetime.now(UTC)
    elif change == "revision":
        agent.name = "다른 이름"
    elif change == "generation":
        main.main_generation += 1
    else:
        await validate_ag_ui_queue_delivery(db, ctx, row)
        return
    await db.commit()
    with pytest.raises(AppError) as error:
        await validate_ag_ui_queue_delivery(db, ctx, row)
    status = 404 if change == "archive" else 409
    assert error.value.status == status
    assert (await client.post(endpoint, json=body)).status_code == status
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 1


@pytest.mark.parametrize("change", ["archive", "revision", "ok"])
async def test_promotion_checks_selection_before_stopping_predecessor(
    db, client, detached_reader, selection, change
):
    from datetime import UTC, datetime

    from app.models.conversation_run import ConversationRun

    ctx, body, targets, refs = selection
    cid = ctx.execution_conversation_id
    response = await client.post(_endpoint(cid), json=body)
    assert response.status_code == 200, response.text
    item = (await db.scalars(select(ConversationRunInput))).one()
    predecessor = (await db.scalars(select(ConversationRun))).one()
    url = f"/api/conversations/{cid}/run-inputs/{item.id}/promote"
    payload = {
        "action_id": str(uuid4()),
        "main": body["forwardedProps"]["moldy"]["main"],
        "expected_revision": item.revision,
        "expected_predecessor_run_id": str(predecessor.id),
    }
    target = await db.get_one(Agent, UUID(targets[0]["id"]))
    if change == "archive":
        target.archived_at = datetime.now(UTC)
    if change == "revision":
        target.name = "바뀐 이름"
    await db.commit()
    result = await client.post(url, json=payload)
    await db.refresh(item)
    await db.refresh(predecessor)
    if change == "ok":
        assert result.status_code == 200, result.text
        assert item.revision == 2
        assert predecessor.cancel_requested_at
        assert (await client.post(url, json=payload)).status_code == 200
        await db.refresh(item)
        assert item.revision == 2
    else:
        assert result.status_code == (404 if change == "archive" else 409), result.text
        assert item.revision == 1 and item.priority == 0
        assert predecessor.cancel_requested_at is None and predecessor.is_active


@pytest.mark.parametrize("mode", ["off", "mask"])
async def test_reference_is_rechecked_for_queue_inbox_and_single_read(
    db, client, selection, detached_reader, mode
):
    from datetime import UTC, datetime

    from tests.test_returned_turns import config

    ctx, body, targets, refs = selection
    await config(db, mode)
    cid = ctx.execution_conversation_id
    base = f"/api/conversations/{cid}"
    assert (await client.post(_endpoint(cid), json=body)).status_code == 200
    item = (await db.scalars(select(ConversationRunInput))).one()
    target = await db.get_one(Agent, UUID(targets[0]["id"]))
    timestamp = target.updated_at
    before = item.input_payload
    for revoked in (True, False):
        target.archived_at = datetime.now(UTC) if revoked else None
        if not revoked:
            target.updated_at = timestamp
        await db.commit()
        for path in ("/inbox", "/run-inputs", f"/run-inputs?input_id={item.id}"):
            response = await client.get(base + path)
            assert response.status_code == 200 and str(item.id) in response.text
            if revoked:
                assert "@리서처" not in response.text and targets[0]["id"] not in response.text
            else:
                assert "@리서처" in response.text
            if path != "/inbox":
                data = response.json()
                row = data["items"][0]
                if revoked:
                    assert row["selection_unavailable"] and not row["protected_text_actions"]
                else:
                    assert row["selection_refs"] == [
                        {
                            "kind": "agent",
                            "id": targets[0]["id"],
                            "position": 1,
                            "revision": targets[0]["revision"],
                        }
                    ]
                    assert row["protected_text_actions"] == ["queue_edit", "promote"]
        await db.refresh(item)
        assert item.input_payload == before and item.revision == 1


async def test_text_edit_keeps_the_selected_identity_and_serializes_tabs(
    db, client, detached_reader, selection
):
    from tests.test_web_changes import edit

    ctx, body, targets, refs = selection
    cid = ctx.execution_conversation_id
    assert (await client.post(_endpoint(cid), json=body)).status_code == 200
    item = (await db.scalars(select(ConversationRunInput))).one()
    url = f"/api/conversations/{cid}/run-inputs/{item.id}"
    main = body["forwardedProps"]["moldy"]["main"]

    async def send(key, text):
        return await client.patch(url, json={**edit(key, item.id, text), "main": main})

    assert (await send(uuid4(), "다른 사람에게 물어봐")).status_code == 409
    assert (await send(uuid4(), "@리서처와 @리서처")).status_code == 409
    key = uuid4()
    text = "내일 @리서처에게 물어봐"
    result = await send(key, text)
    assert result.status_code == 200, result.text
    assert (await send(key, text)).status_code == 200
    assert (await send(uuid4(), "모레 @리서처에게 물어봐")).status_code == 409
    await db.refresh(item)
    assert item.revision == 2 and text in str(item.input_payload)
    assert (await db.scalars(select(MoldyStep.source_ref))).one() == UUID(targets[0]["id"])


async def test_feature_read_has_position_and_allowlisted_operation_only(
    db, client, detached_reader
):
    ctx, body = await seed_main(db)
    cid = ctx.execution_conversation_id
    body["messages"][0]["content"] = "/업무 시작 계획해 줘"
    body["forwardedProps"]["moldy"]["composerRefs"] = {
        "version": 1,
        "bindings": [{"key": "f", "kind": "feature", "id": "task.start", "revision": "1"}],
        "segments": [{"ref": "f", "display": "/업무 시작"}, {"text": " 계획해 줘"}],
    }
    response = await client.post(_endpoint(cid), json=body)
    assert response.status_code == 200, response.text
    data = (await client.get(f"/api/conversations/{cid}/run-inputs")).json()["items"][0]
    assert data["selection_refs"] == [{"kind": "feature", "operation": "task.start", "position": 0}]
    assert "selection_unavailable" not in data
    assert (await db.scalars(select(MoldyWork.operation))).one() == "chat.selection"


async def test_role_search_cannot_replace_an_explicit_choice(
    db, client, detached_reader, selection
):
    from app.agent_runtime.moldy_platform import ReadRequest
    from app.exceptions import AppError
    from app.models.conversation_run import ConversationRun
    from app.services.moldy_platform import read

    ctx, body, targets, _ = selection
    from app.services.conversation_run_state import transition_run

    predecessor = (await db.scalars(select(ConversationRun))).one()
    await transition_run(db, predecessor, "completed")
    other = await db.get_one(Agent, UUID(targets[1]["id"]))
    other.description = "날씨 예보"
    await db.commit()
    result = await client.post(_endpoint(ctx.execution_conversation_id), json=body)
    assert result.status_code == 200, result.text
    row = (await db.scalars(select(ConversationRunInput))).one()
    run = await db.get_one(ConversationRun, row.run_id)
    if run.status == "queued":
        await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-pinned")
    assert run.status == "running"
    await db.commit()
    assert run.metadata_json["moldy_selection_input"]
    query = ReadRequest(kind="agent", query="날씨")
    for _ in range(2):
        data = await read(db, run, query)
        assert [item["url"] for item in data["items"]] == [targets[0]["url"]]
        assert data["explicit"] is True
        assert data["items"][0]["description"] == "기술 동향 조사"
        assert data["items"][0]["examples"] == ["주간 기술 보고서를 작성해 줘"]
        assert "sensitive" not in str(data) and "날씨 예보" not in str(data)
    chosen = await db.get_one(Agent, UUID(targets[0]["id"]))
    chosen.name = "교체됨"
    await db.commit()
    with pytest.raises(AppError) as err:
        await read(db, run, query)
    assert err.value.status == 409


async def test_homonyms_are_bound_by_key_version_and_branch(db, client, detached_reader, selection):
    from copy import deepcopy

    from app.models.conversation import Conversation
    from app.services.moldy_context import record_main_branch
    from app.services.moldy_selections import selected
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID

    target, first, candidates, _ = selection
    ctx = unit_context(TEST_USER_ID)
    cid = target.execution_conversation_id
    endpoint = _endpoint(cid)
    accepted = await client.post(endpoint, json=first)
    assert accepted.status_code == 200, accepted.text
    for patch in [{"revision": "later"}, {"id": candidates[1]["id"]}]:
        conflict = deepcopy(first)
        conflict["forwardedProps"]["moldy"]["composerRefs"]["bindings"][0].update(patch)
        denied = await client.post(endpoint, json=conflict)
        assert (
            denied.status_code == 409 and denied.json()["error"]["code"] == "AG_UI_RUN_ID_CONFLICT"
        )
    second = deepcopy(first)
    second["runId"] = str(uuid4())
    second["forwardedProps"]["moldy"]["composerRefs"]["bindings"][0].update(
        id=candidates[1]["id"], revision=candidates[1]["revision"]
    )
    other = await client.post(endpoint, json=second)
    assert other.status_code == 200, other.text
    rows = list(
        await db.scalars(
            select(ConversationRunInput)
            .filter_by(conversation_id=cid)
            .order_by(ConversationRunInput.position)
        )
    )
    assert len(rows) == 2
    for row, expected in zip(rows, candidates, strict=True):
        picks = await selected(db, ctx, cid, row.id)
        assert len(picks) == 1 and str(picks[0]["id"]) == expected["id"]
        canceled = await client.delete(
            f"/api/conversations/{cid}/run-inputs/{row.id}",
            params={"expected_revision": row.revision},
        )
        assert canceled.status_code == 200, canceled.text
    conv = await db.get_one(Conversation, cid)
    await record_main_branch(db, conv, "new-checkpoint")
    conv.active_branch_checkpoint_id = "new-checkpoint"
    await db.commit()
    for body, original in ((first, accepted), (second, other)):
        replay = await client.post(endpoint, json=body)
        assert replay.status_code == 200, replay.text
        assert replay.headers["x-moldy-message-id"] == original.headers["x-moldy-message-id"]
        assert (
            await client.post(endpoint, json={**body, "runId": str(uuid4())})
        ).status_code == 409
    assert (
        await db.scalar(
            select(func.count()).select_from(ConversationRunInput).filter_by(conversation_id=cid)
        )
        == 2
    )


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("change", ["archive", "revision", "other", "off", "rights"])
async def test_agent_choice_is_rechecked_on_each_model_call(
    db, client, selection, detached_reader, change, monkeypatch
):
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from langchain_core.messages import HumanMessage

    from app.agent_runtime.moldy_budget import MainHistory
    from app.authz import runtime
    from app.authz.conversation_agent_checks import require_agent_run
    from app.authz.org_context import OrgContext
    from app.chat_recovery.fence import ExecutionPermissionChanged, claim_run_owner, run_fence_scope
    from app.feature_settings import MOLDY_MAIN, with_feature
    from app.models.conversation_run import ConversationRun
    from app.models.organization import Organization
    from app.models.spend_event import SpendEvent
    from app.services.conversation_run_queue_claim import claim_next_input
    from app.services.conversation_run_state import transition_run
    from tests.agent_runtime.test_moldy_budget import prompt
    from tests.authz.agent_route_fixture import ME, enforce

    main, body, targets, _ = selection
    cid = main.execution_conversation_id
    ctx = OrgContext(main.org_id, main.tenant_id, main.user_id)
    assert (await client.post(_endpoint(cid), json=body)).status_code == 200
    prior = (await db.scalars(select(ConversationRun).filter_by(conversation_id=cid))).one()
    await transition_run(db, prior, "completed")
    await db.commit()
    claimed = await claim_next_input(db, conversation_id=cid, context=ctx)
    assert claimed
    worker = "moldy-eg-e-model"
    run = claimed.run
    await transition_run(db, run, "running", worker_instance_id=worker)
    fence = claim_run_owner(run, worker)
    await db.commit()
    assert run.metadata_json and run.metadata_json["moldy_selection_input"] == str(claimed.input.id)
    handler = AsyncMock()
    current = prompt(
        [HumanMessage(content=body["messages"][0]["content"], id=str(claimed.input.id))]
    )
    with run_fence_scope(fence):
        await MainHistory().awrap_model_call(current, handler)
        handler.assert_awaited_once()
        assert handler.await_args and "@리서처" in str(handler.await_args.args[0].messages)
        before = await db.scalar(select(func.count()).select_from(SpendEvent))
        assert run.agent_id is not None
        kept = (ME, "can_run", run.agent_id)
        if change == "rights":
            monkeypatch.setattr(
                runtime, "_current", enforce(kept, (ME, "can_run", UUID(targets[1]["id"])))
            )
            await require_agent_run(ctx, run.agent_id)
        elif change == "off":
            org = await db.get_one(Organization, ctx.org_id)
            org.settings = with_feature(org.settings, MOLDY_MAIN, False)
        else:
            target = await db.get_one(Agent, UUID(targets[int(change == "other")]["id"]))
            if change == "revision":
                target.name = "다른 이름"
            else:
                target.archived_at = datetime.now(UTC)
        await db.commit()
        if change == "other":
            await MainHistory().awrap_model_call(current, handler)
            assert handler.await_count == 2
        else:
            with pytest.raises(ExecutionPermissionChanged):
                await MainHistory().awrap_model_call(current, handler)
            handler.assert_awaited_once()
            if change == "rights":
                monkeypatch.setattr(
                    runtime, "_current", enforce(kept, (ME, "can_run", UUID(targets[0]["id"])))
                )
                await MainHistory().awrap_model_call(current, handler)
                assert handler.await_count == 2
        assert await db.scalar(select(func.count()).select_from(SpendEvent)) == before
