"""Reassignment consent identifies the invitation and accounts that will fund the attempt."""

import json
import time
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import tenant_encryption
from app.credentials.oauth_refresh import resolve_oauth_credential
from app.credentials.registry import registry
from app.exceptions import AppError
from app.models.agent_subagent import AgentSubAgentLink
from app.models.credential import Credential
from app.models.model import Model
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_command import RoomWorkCommand
from app.models.tool import AgentToolLink
from app.services.room_automation_grants import grant_terms
from app.services.room_work_consent import consent_terms, recheck_room_command_consent
from app.services.rooms_participants import invite_agent, remove_agent
from tests.authz.d04_support import OTHER_USER_ID, add_tool
from tests.authz.e01_support import add_credential
from tests.authz.p14_mock_gmail import (
    DEFINITION,
    gmail_credential,
    gmail_values,
    old_release_reconnect,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession, make_agent, make_model
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz, make_direct_work


@pytest.fixture
async def proposal(db: AsyncSession) -> tuple[DirectWork, RoomRequest]:
    scene = await make_direct_work(db)
    request = RoomRequest(
        room_id=scene.room.id,
        org_id=scene.actor.org_id,
        tenant_id=scene.actor.tenant_id,
        requester_user_id=scene.actor.user_id,
        member_period_id=scene.period.id,
        message_id=scene.message.id,
        max_cost_usd=Decimal("3.50"),
    )
    db.add(request)
    await db.flush()
    return scene, request


async def test_consent_expires_when_same_agent_returns_on_a_new_invitation(
    db: AsyncSession, proposal: tuple[DirectWork, RoomRequest]
) -> None:
    scene, request = proposal
    [root] = scene.agents
    before = await consent_terms(db, scene.actor, request, root)
    assert before["target_agent_id"] == str(root.id)
    assert Decimal(str(before["request_max_cost_usd"])) == Decimal("3.50")
    assert before["estimated_cost_usd"] is None
    assert await consent_terms(db, scene.actor, request, root) == before

    await remove_agent(db, scene.actor, scene.room, scene.authz, agent_id=root.id)
    with pytest.raises(AppError):
        await consent_terms(db, scene.actor, request, root)
    await invite_agent(db, scene.actor, scene.room, scene.authz, agent_id=root.id, role="member")
    after = await consent_terms(db, scene.actor, request, root)
    assert after["target_agent_id"] == before["target_agent_id"]
    assert after["room_agent_id"] != before["room_agent_id"]


async def test_zero_cost_quote_covers_the_root_children_and_fallbacks(
    db: AsyncSession, proposal: tuple[DirectWork, RoomRequest]
) -> None:
    scene, request = proposal
    [root] = scene.agents
    primary = await db.get_one(Model, root.model_id)
    primary.cost_per_input_token = primary.cost_per_output_token = Decimal(0)
    await db.flush()
    single = await consent_terms(db, scene.actor, request, root)
    assert single["cost_estimate_basis"] == "zero_catalog_rates"
    assert Decimal(str(single["estimated_cost_usd"])) == 0

    fallback = await make_model(
        db, model_name="free-fallback", cost_per_input_token=0, cost_per_output_token=0
    )
    child_model = await make_model(
        db, model_name="free-child", cost_per_input_token=0, cost_per_output_token=0
    )
    root.model_fallback_list = [str(fallback.id)]
    child = await make_agent(db, model_id=child_model.id)
    db.add(AgentSubAgentLink(parent_agent_id=root.id, sub_agent_id=child.id))
    await db.flush()
    all_free = await consent_terms(db, scene.actor, request, root)
    assert Decimal(str(all_free["estimated_cost_usd"])) == 0
    assert all_free["cost_estimate_basis"] == "zero_catalog_rates"

    fallback.cost_per_output_token = None
    await db.flush()
    unknown = await consent_terms(db, scene.actor, request, root)
    assert unknown["estimated_cost_usd"] is None
    assert unknown["cost_estimate_basis"] == "unquoted"

    fallback.cost_per_output_token = Decimal(0)
    child_model.cost_per_input_token = Decimal("0.000001")
    await db.flush()
    paid = await consent_terms(db, scene.actor, request, root)
    assert paid["estimated_cost_usd"] is None
    assert paid["cost_estimate_basis"] == "unquoted"


async def test_free_model_with_external_tool_has_no_total_cost_quote(
    db: AsyncSession, proposal: tuple[DirectWork, RoomRequest]
) -> None:
    scene, request = proposal
    [root] = scene.agents
    primary = await db.get_one(Model, root.model_id)
    primary.cost_per_input_token = primary.cost_per_output_token = Decimal(0)
    tool = await add_tool(db, name="External HTTP")
    db.add(AgentToolLink(agent_id=root.id, tool_id=tool.id))
    await db.flush()
    terms = await consent_terms(db, scene.actor, request, root)
    assert terms["estimated_cost_usd"] is None
    assert terms["cost_estimate_basis"] == "unquoted"


async def test_child_identity_changes_the_connection_subject_under_a_fixed_parent(
    db: AsyncSession, proposal: tuple[DirectWork, RoomRequest]
) -> None:
    scene, request = proposal
    [root] = scene.agents
    child = await make_agent(db, user_id=OTHER_USER_ID, model_id=root.model_id)
    db.add(AgentSubAgentLink(parent_agent_id=root.id, sub_agent_id=child.id))
    await db.flush()
    fixed = await consent_terms(db, scene.actor, request, root)
    child.identity_mode = "per_user"
    await db.flush()
    personal = await consent_terms(db, scene.actor, request, root)

    for terms, mode, subject in (
        (fixed, "fixed", OTHER_USER_ID),
        (personal, "per_user", scene.actor.user_id),
    ):
        actors = terms["actors"]
        assert isinstance(actors, list)
        by_agent = {actor["agent_id"]: actor for actor in actors}
        assert set(by_agent) == {str(root.id), str(child.id)}
        assert by_agent[str(root.id)]["identity_mode"] == "fixed"
        assert by_agent[str(root.id)]["credential_subject_user_id"] == str(scene.actor.user_id)
        assert by_agent[str(child.id)]["identity_mode"] == mode
        assert by_agent[str(child.id)]["credential_subject_user_id"] == str(subject)


async def test_changing_model_or_connection_invalidates_terms_without_copying_private_fields(
    db: AsyncSession, proposal: tuple[DirectWork, RoomRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, request = proposal
    [root] = scene.agents
    root.system_prompt = "private prompt sentinel"
    first, second = (
        Credential(
            user_id=root.user_id,
            org_id=root.org_id,
            tenant_id=root.tenant_id,
            definition_key="openai",
            name=f"private account name {index}",
            data_encrypted=f"private ciphertext sentinel {index}",
            key_id="test",
        )
        for index in range(2)
    )
    db.add_all([first, second])
    await db.flush()
    root.llm_credential_id = first.id
    await db.flush()

    def deny_decrypt(*args: object, **kwargs: object) -> None:
        pytest.fail("previewing consent opened a secret")

    monkeypatch.setattr("app.security.cipher.decrypt", deny_decrypt)
    monkeypatch.setattr("app.security.cipher.decrypt_tenant", deny_decrypt)
    original = await consent_terms(db, scene.actor, request, root)
    assert str(first.id) in json.dumps(original)

    root.llm_credential_id = second.id
    await db.flush()
    rebound = await consent_terms(db, scene.actor, request, root)
    assert rebound != original
    assert str(second.id) in json.dumps(rebound)

    replacement = await make_model(db, model_name="replacement")
    root.model_id = replacement.id
    await db.flush()
    remodeled = await consent_terms(db, scene.actor, request, root)
    assert remodeled != rebound
    encoded = json.dumps([original, rebound, remodeled])
    assert "private prompt sentinel" not in encoded
    assert "private ciphertext sentinel" not in encoded
    assert "private account name" not in encoded


async def test_shared_tool_account_and_per_user_binding_changes_are_visible_in_consent(
    db: AsyncSession, proposal: tuple[DirectWork, RoomRequest]
) -> None:
    scene, request = proposal
    [root] = scene.agents
    tool = await add_tool(db, owner=OTHER_USER_ID)
    shared = await add_credential(db, owner=OTHER_USER_ID)
    personal = await add_credential(db, owner=scene.actor.user_id)
    replacement = await add_credential(db, owner=scene.actor.user_id)
    tool.credential_id = shared.id
    db.add(AgentToolLink(agent_id=root.id, tool_id=tool.id))
    await db.flush()

    async def connection() -> dict:
        terms = await consent_terms(db, scene.actor, request, root)
        actors = terms["actors"]
        assert isinstance(actors, list)
        [actor] = actors
        assert actor["credential_subject_user_id"] == str(scene.actor.user_id)
        [item] = actor["connections"]
        assert (item["kind"], item["resource_id"]) == ("tool", str(tool.id))
        return item

    shared_terms = await connection()
    assert shared_terms["mode"] == "shared"
    assert shared_terms["credential"]["id"] == str(shared.id)
    assert shared_terms["credential"]["owner_user_id"] == str(OTHER_USER_ID)

    tool.credential_id = None
    tool.credential_mode = "per_user"
    tool.credential_definition_key = personal.definition_key
    binding = ResourceCredentialBinding(
        tenant_id=scene.actor.tenant_id,
        org_id=scene.actor.org_id,
        resource_type="tool",
        resource_id=tool.id,
        user_id=scene.actor.user_id,
        credential_id=personal.id,
    )
    db.add(binding)
    db.add(
        ResourceCredentialBinding(
            tenant_id=scene.actor.tenant_id,
            org_id=scene.actor.org_id,
            resource_type="tool",
            resource_id=tool.id,
            user_id=OTHER_USER_ID,
            credential_id=shared.id,
        )
    )
    await db.flush()
    personal_terms = await connection()
    assert personal_terms["mode"] == "per_user"
    assert personal_terms["credential"]["id"] == str(personal.id)
    assert personal_terms["credential"]["owner_user_id"] == str(scene.actor.user_id)

    binding.credential_id = replacement.id
    await db.flush()
    assert (await connection())["credential"]["id"] == str(replacement.id)


@pytest.fixture
async def dispatched(
    db: AsyncSession, proposal: tuple[DirectWork, RoomRequest]
) -> tuple[DirectWork, RoomAssignment, RoomWorkCommand]:
    scene, request = proposal
    [root] = scene.agents
    terms = await consent_terms(db, scene.actor, request, root, authz=scene.authz)
    invitation = UUID(str(terms["room_agent_id"]))
    scope = {"room_id": request.room_id, "org_id": request.org_id, "tenant_id": request.tenant_id}
    task = RoomTask(**scope, request_id=request.id, initial_room_agent_id=invitation)
    db.add(task)
    await db.flush()
    assigned = {
        **scope,
        "request_id": request.id,
        "task_id": task.id,
        "room_agent_id": invitation,
        "agent_id": root.id,
        "identity_mode": root.identity_mode,
        "credential_subject_user_id": root.user_id,
    }
    previous = RoomAssignment(**assigned, attempt_no=1, status="canceled", is_current=False)
    active = RoomAssignment(**assigned, attempt_no=2, status="queued", is_current=True)
    db.add_all([previous, active])
    await db.flush()
    command = RoomWorkCommand(
        **scope,
        request_id=request.id,
        task_id=task.id,
        actor_user_id=scene.actor.user_id,
        client_request_id=uuid4(),
        expected_assignment_id=previous.id,
        result_assignment_id=active.id,
        target_agent_id=root.id,
        operation="retry",
        status="applied",
        snapshot={
            "terms": terms,
            "actor_period": str(scene.period.id),
            "receipt_status": "applied",
        },
    )
    db.add(command)
    await db.commit()
    return scene, active, command


@pytest.mark.parametrize("operation", ["retry", "reassign", "confirm_retry", "confirm_proposal"])
async def test_dispatch_accepts_only_the_current_requester_approved_attempt(
    db: AsyncSession,
    dispatched: tuple[DirectWork, RoomAssignment, RoomWorkCommand],
    operation: str,
) -> None:
    scene, attempt, command = dispatched
    command.operation = operation
    await db.flush()
    await recheck_room_command_consent(db, scene.actor, command, authz=scene.authz)
    attempt.is_current = False
    await db.flush()
    with pytest.raises(AppError) as superseded:
        await recheck_room_command_consent(db, scene.actor, command, authz=scene.authz)
    assert superseded.value.status == 404


async def test_dispatch_refuses_a_model_account_added_after_requester_consent(
    db: AsyncSession, dispatched: tuple[DirectWork, RoomAssignment, RoomWorkCommand]
) -> None:
    scene, _, command = dispatched
    [root] = scene.agents
    await recheck_room_command_consent(db, scene.actor, command, authz=scene.authz)
    new_account = await add_credential(db, definition_key="openai")
    root.llm_credential_id = new_account.id
    await db.flush()
    with pytest.raises(AppError) as changed:
        await recheck_room_command_consent(db, scene.actor, command, authz=scene.authz)
    assert changed.value.status == 409


async def test_dispatch_rechecks_live_run_permission_and_original_invitation(
    db: AsyncSession, dispatched: tuple[DirectWork, RoomAssignment, RoomWorkCommand]
) -> None:
    scene, _, command = dispatched
    [root] = scene.agents
    await recheck_room_command_consent(db, scene.actor, command, authz=scene.authz)
    room_access_only = direct_work_authz(scene.room, [])
    with pytest.raises(AppError) as revoked:
        await recheck_room_command_consent(db, scene.actor, command, authz=room_access_only)
    assert revoked.value.status == 404

    await remove_agent(db, scene.actor, scene.room, scene.authz, agent_id=root.id)
    await invite_agent(db, scene.actor, scene.room, scene.authz, agent_id=root.id, role="member")
    with pytest.raises(AppError) as replaced:
        await recheck_room_command_consent(db, scene.actor, command, authz=scene.authz)
    assert replaced.value.status == 409


@pytest.mark.parametrize(
    ("operation", "status", "actor"),
    [
        ("retry", "proposed", None),
        ("cancel", "applied", None),
        ("reassign", "applied", OTHER_USER_ID),
    ],
)
async def test_proposals_stops_and_other_actors_cannot_authorize_dispatch(
    db: AsyncSession,
    dispatched: tuple[DirectWork, RoomAssignment, RoomWorkCommand],
    operation: str,
    status: str,
    actor: UUID | None,
) -> None:
    scene, _, command = dispatched
    command.operation, command.status = operation, status
    context = scene.actor if actor is None else unit_context(actor)
    command.actor_user_id = context.user_id
    await db.flush()
    with pytest.raises(AppError) as denied:
        await recheck_room_command_consent(db, context, command, authz=scene.authz)
    assert denied.value.status == 404


@pytest.mark.parametrize("change", ["refreshed", "reconnected", "previous-release-reconnect"])
async def test_another_runs_token_refresh_keeps_the_consent_and_the_automation_grant(
    db: AsyncSession,
    proposal: tuple[DirectWork, RoomRequest],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """The consent freezes the accounts and routes: another run's refresh of a tool's
    OAuth token (same account, new tokens) keeps the requester's consent and the Room
    automation's grant, so the automation run and its later posts go on; reconnecting
    the tool (maybe another account) still changes both, also when the previous release
    writes the reconnect (rolling deploy, rollback) without knowing the revision column.
    The version stays the row's ``updated_at``, which the previous release records, so a
    consent either release writes after the refresh matches."""
    reconnect = change != "refreshed"
    scene, request = proposal
    [root] = scene.agents
    model = await db.get_one(Model, root.model_id)
    model.cost_per_input_token = model.cost_per_output_token = Decimal(0)
    account = await add_credential(db, owner=scene.actor.user_id, definition_key="openai")
    root.llm_credential_id = account.id
    tool = await add_tool(db, owner=scene.actor.user_id)
    mail = await gmail_credential(db, scene.actor.user_id, "expired-token", expires_in=-60)
    mail_id = mail.id
    tool.credential_id = mail_id
    db.add(AgentToolLink(agent_id=root.id, tool_id=tool.id))
    await db.commit()

    async def refresh(_values: dict[str, Any]) -> dict[str, Any]:
        return {"access_token": "fresh-token", "expires_at": time.time() + 3600}

    monkeypatch.setattr(registry.require(DEFINITION), "pre_authentication", refresh)

    async def grant() -> tuple[UUID, UUID, str]:
        return await grant_terms(
            db,
            scene.actor,
            scene.room.id,
            root.id,
            {account.id, mail_id},
            Decimal("1.00"),
            scene.authz,
        )

    pinned = await grant()
    consented = await consent_terms(db, scene.actor, request, root)
    actors = consented["actors"]
    assert isinstance(actors, list)
    [connection] = actors[0]["connections"]
    stored = await db.get_one(Credential, mail_id, populate_existing=True)
    assert connection["credential"]["version"] == stored.updated_at.isoformat()
    async with TestSession() as other:
        row = await other.get_one(Credential, mail_id)
        refreshed = await resolve_oauth_credential(other, row)
        assert refreshed.values is not None
        assert refreshed.values["access_token"] == "fresh-token"
        if change == "reconnected":
            row = await other.get_one(Credential, mail_id)
            await tenant_encryption.seal(row, gmail_values("other-account-token"), db=other)
            await other.commit()
    if change == "previous-release-reconnect":
        await old_release_reconnect(TestSession, mail_id, "other-account-token")

    assert (await grant() == pinned) is not reconnect
    current = await consent_terms(db, scene.actor, request, root)
    assert (current == consented) is not reconnect
    actors = current["actors"]
    assert isinstance(actors, list)
    [connection] = actors[0]["connections"]
    stored = await db.get_one(Credential, mail_id, populate_existing=True)
    assert connection["credential"]["version"] == stored.updated_at.isoformat()
