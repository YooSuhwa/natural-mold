from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyContext, MoldyProfile
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import (
    _body,
    _endpoint,
    _remote_predecessor,
)
from tests.test_ag_ui_command_http import (
    detached_reader as detached_reader,
)


async def seed_main(db):
    cid = await seed_conversation_with_agent()
    conv = await db.get_one(Conversation, cid)
    scope = {"tenant_id": conv.tenant_id, "org_id": conv.org_id, "user_id": conv.user_id}
    from app.models.agent import Agent

    managed = await db.get_one(Agent, conv.agent_id)
    managed.is_moldy_managed = True
    await db.flush()
    profile = MoldyProfile(
        **scope, agent_id=conv.agent_id, main_conversation_id=cid, main_generation=2
    )
    db.add(profile)
    await db.flush()
    ctx = MoldyContext(
        **scope,
        profile_id=profile.id,
        execution_conversation_id=cid,
        main_conversation_id=cid,
        main_generation=2,
        context_revision=3,
    )
    db.add(ctx)
    await db.commit()
    await _remote_predecessor(db, cid)
    body = _body(cid)
    body["forwardedProps"] = {
        "moldy": {
            "main": {
                "main_conversation_id": str(cid),
                "main_generation": 2,
                "context_revision": 3,
                "checkpoint_id": None,
            }
        }
    }
    return ctx, body


@pytest.mark.parametrize(
    ("override", "status"),
    [
        (None, 422),
        ({"checkpoint_id": "old"}, 409),
        ({"context_revision": 2}, 409),
        ({"main_generation": 1}, 409),
        ({"main_generation": True}, 422),
        ({"main_conversation_id": str(uuid4())}, 404),
        ({"target": str(uuid4())}, 422),
    ],
)
async def test_main_admission_rejects_before_queue(db, client, detached_reader, override, status):
    ctx, body = await seed_main(db)
    if override is None:
        del body["forwardedProps"]
    else:
        body["forwardedProps"]["moldy"]["main"].update(override)
    response = await client.post(_endpoint(ctx.execution_conversation_id), json=body)
    assert response.status_code == status, response.text
    for model in (AgUiCommandReceipt, ConversationRunInput):
        assert await db.scalar(select(func.count()).select_from(model)) == 0
    assert not detached_reader


async def test_main_receipt_after_branch_change_is_readable_but_new_input_is_stale(
    db, client, detached_reader
):
    ctx, body = await seed_main(db)
    endpoint = _endpoint(ctx.execution_conversation_id)
    first = await client.post(endpoint, json=body)
    assert first.status_code == 200, first.text
    ctx.context_revision += 1
    await db.commit()
    replay = await client.post(endpoint, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.headers["x-moldy-message-id"] == first.headers["x-moldy-message-id"]
    stale = await client.post(endpoint, json={**body, "runId": "other"})
    assert stale.status_code == 409, stale.text
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 1


async def test_revocation_and_settings_block_new_writes(db, client, detached_reader):
    from app.feature_settings import MOLDY_MAIN, with_feature
    from app.models.organization import Organization, OrganizationMember

    ctx, body = await seed_main(db)
    endpoint = _endpoint(ctx.execution_conversation_id)
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    assert (await client.post(endpoint, json=body)).status_code == 404
    org.settings = with_feature(org.settings, MOLDY_MAIN, None)
    await db.commit()
    assert (await client.post(endpoint, json=body)).status_code == 200
    member = await db.get_one(OrganizationMember, (ctx.org_id, ctx.user_id))
    member.status = "removed"
    await db.commit()
    denied = await client.post(endpoint, json=body)
    assert denied.status_code in {403, 404}
    assert len(detached_reader) == 1


async def test_branch_round_trip_invalidates_stale_tab(db, client, detached_reader):
    from app.schemas.conversation_scope import ConversationBranchMutation
    from app.services.chat.conversation_mutations import set_active_branch
    from tests.authz.unit_scope_fixture import unit_context

    ctx, body = await seed_main(db)
    for checkpoint in ("other", None):
        await set_active_branch(
            db,
            ConversationBranchMutation(
                ctx.execution_conversation_id, unit_context(ctx.user_id), checkpoint
            ),
        )
    await db.commit()
    assert (
        await client.post(_endpoint(ctx.execution_conversation_id), json=body)
    ).status_code == 409
    assert not detached_reader


async def test_unsupported_references_do_not_fall_back_to_plain_text(db, client, detached_reader):
    ctx, body = await seed_main(db)
    body["forwardedProps"]["moldy"]["composerRefs"] = [{"kind": "agent", "id": str(uuid4())}]
    response = await client.post(_endpoint(ctx.execution_conversation_id), json=body)
    assert response.status_code == 422
    for model in (AgUiCommandReceipt, ConversationRunInput):
        assert await db.scalar(select(func.count()).select_from(model)) == 0
    assert not detached_reader


async def test_hidden_room_cannot_be_reused_as_a_main_or_search_scope(db, client, detached_reader):
    from app.authz.org_context import OrgContext
    from app.exceptions import AppError
    from app.schemas.moldy import MainContext
    from app.services.moldy_context import resolve_main_target

    context, body = await seed_main(db)
    cid = context.execution_conversation_id
    conv = await db.get_one(Conversation, cid)
    conv.source = "room"
    await db.commit()
    actor = OrgContext(context.org_id, context.tenant_id, context.user_id)
    main = MainContext.model_validate(body["forwardedProps"]["moldy"]["main"])
    with pytest.raises(AppError) as rejected:
        await resolve_main_target(db, actor, cid, main)
    assert rejected.value.status == 404
    assert (await client.post(_endpoint(cid), json=body)).status_code == 404
    assert (
        await client.post(
            "/api/moldy/candidates/search",
            json={"trigger": "+", "conversation_id": str(cid), "query": ""},
        )
    ).status_code == 404
    assert (await client.get("/api/moldy/home")).status_code == 404
    assert not await db.scalar(select(AgUiCommandReceipt.public_run_id))
    assert not await db.scalar(select(ConversationRunInput.id))
    assert not detached_reader
