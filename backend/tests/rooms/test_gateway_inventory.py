"""Private chat contracts that the Rooms ingress, worker and reader cannot inherit."""

import ast
import sys
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit, admit_unenforced
from app.conversation_gate.policy import GatePolicy, GateScope
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import (
    AdmittedRoomText,
    RoomTextScope,
    admitted_room_text_digest,
    inspect_room_text,
    read_room_text_policy,
)
from app.conversation_runs.commands import command_identity
from app.conversation_runs.inbox import (
    AgentInput,
    InputSender,
    StartedInput,
    UserMessage,
    admit_inbox_post,
    inbox_gate_value,
    post_to_inbox,
)
from app.conversation_runs.sources import web_input_path
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.guardrails.pinning import admission_policy_for_input, pin_admission_guardrails
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.organization import Tenant
from app.models.room_journal import RoomMessageVersion
from app.security.ag_ui_delivery_envelope import (
    InvalidDelivery,
    admit_private_delivery,
    open_delivery,
)
from app.services.ag_ui_read_cursor import (
    CursorScope,
    InvalidReadCursor,
    frame_cursor,
    parse_cursor,
)
from app.services.ag_ui_read_target import cursor_scope_for, resolve_web_read_policy
from app.services.ag_ui_web_gate import prepare_web_intake
from app.services.agent_execution_acceptance import (
    OwnedExecutionRequest,
    _preview_value,
    accept_owned_execution,
    admit_chat_execution,
)
from app.services.conversation_run_creation import create_run_from_locked_proof
from app.services.room_journal import claim_command, command_digests
from app.services.room_message_versions import append_message_version
from tests.authz.execution_gateway_testkit import seed_graph
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.direct_work_fixture import make_direct_work
from tests.rooms.room_execution_fixture import ExecutionRows, next_room_attempt, seed_room_execution
from tests.test_ag_ui_start import _wire

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from rooms_contract.gateway_inventory import (  # noqa: E402
    EXPECTED,
    ROOM_TEXT_MODELS,
    discover,
    gate_references,
)

APP = Path(__file__).resolve().parents[2] / "app"


def test_every_gateway_reference_has_a_channel_decision() -> None:
    assert discover(APP) == EXPECTED


@pytest.mark.parametrize("symbol", sorted(EXPECTED))
def test_added_consumer_requires_an_explicit_decision(symbol: str) -> None:
    # A new module, aliased import and named constructor must all be discoverable.
    target = "renamed.from_context" if symbol == "GateScope" else "renamed"
    source = f"from existing import {symbol} as renamed\ndef new_owner():\n    return {target}()"
    assert gate_references("new_module", source) == {symbol: {"new_module:new_owner"}}
    assert "new_module:new_owner" not in EXPECTED[symbol]


@pytest.mark.parametrize(
    "write",
    [
        "Row()",
        "create_row(Row)",
        "create_row(Row.__table__)",
        "models.{model}.__table__.update()",
        "db.bulk_insert_mappings(Row, [])",
    ],
)
@pytest.mark.parametrize("model", sorted(ROOM_TEXT_MODELS))
def test_first_room_text_writer_requires_ingress_review(write: str, model: str) -> None:
    source = f"""
from models import {model} as Row
from sqlalchemy import insert as create_row
def new_owner(db):
    return {write.format(model=model)}
"""
    assert gate_references("new_module", source) == {model: {"new_module:new_owner"}}
    assert "new_module:new_owner" not in EXPECTED[model]


def test_local_supplement_alias_marks_only_its_own_update_as_a_writer() -> None:
    source = """
from sqlalchemy import update
from models import OtherRecord, RoomSupplement
def publish(db):
    row = RoomSupplement
    return db.execute(update(row))
def elsewhere(db):
    row = OtherRecord
    return db.execute(update(row))
"""
    assert gate_references("local_update", source) == {"RoomSupplement": {"local_update:publish"}}


async def test_version_store_requires_the_proof_for_its_exact_body_and_destination(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    scene = await make_direct_work(db, agent_count=0)
    await bind_request_authz(scene.authz)
    message = scene.message
    command_id = UUID(message.client_request_id)
    digests = command_digests(
        scene.actor,
        room_id=scene.room.id,
        command_id=command_id,
        operation="room_post",
        payload={"text": message.body},
        member_period_id=scene.period.id,
    )
    scope = RoomTextScope(
        tenant_id=scene.actor.tenant_id,
        org_id=scene.actor.org_id,
        room_id=scene.room.id,
        actor_user_id=scene.actor.user_id,
        member_period_id=scene.period.id,
        command_id=command_id,
        command_digest=digests.select(None)[1],
        operation="post",
        target_id=message.id,
        target_version=1,
        audience="room",
        thread_id=message.thread_id,
    )
    policy = await read_room_text_policy(db, scene.actor.tenant_id)
    proof = await inspect_room_text(scope, policy, message.body)
    other_message = await inspect_room_text(replace(scope, target_id=uuid4()), policy, message.body)
    digest = admitted_room_text_digest(scope, proof)
    receipt, replay = await claim_command(
        db,
        scene.actor,
        room_id=scene.room.id,
        command_id=command_id,
        operation="room_post",
        payload={"text": message.body},
        member_period_id=scene.period.id,
    )
    assert not replay

    async def write(body: str, admission: AdmittedRoomText | None) -> RoomMessageVersion:
        return await append_message_version(
            db,
            scene.actor,
            message=message,
            expected_version=0,
            receipt=receipt,
            body=body,
            admission=admission,
            body_digest=digest,
            policy_version=policy.version,
            policy_semantic_digest=room_policy_semantic_digest(policy),
            detector_version=policy.detector_version,
        )

    for body, admission in (
        (message.body, None),
        ("an uninspected replacement", proof),
        (message.body, other_message),
    ):
        with pytest.raises(GateRejected):
            await write(body, admission)
        assert (
            await db.scalar(
                select(RoomMessageVersion.id).where(RoomMessageVersion.message_id == message.id)
            )
            is None
        )
    assert (await write(proof.text, proof)).body == proof.text


@pytest.mark.parametrize(
    ("symbol", "owner"),
    [(symbol, owner) for symbol, owners in EXPECTED.items() for owner in sorted(owners)],
)
def test_removed_consumer_invalidates_the_inventory(symbol: str, owner: str) -> None:
    module, function = owner.split(":")
    source = (APP / f"{module}.py").read_text(encoding="utf-8")
    scope: ast.AST = ast.parse(source)
    for name in function.split("."):
        scope = next(
            child
            for child in ast.iter_child_nodes(scope)
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and child.name == name
        )
    assert isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
    # Mutate only the specified caller. Other functions may use the same gate.
    lines = source.splitlines(keepends=True)
    first, end = scope.lineno - 1, scope.end_lineno
    section = "".join(lines[first:end])
    assert symbol in section
    lines[first:end] = [section.replace(symbol, f"removed_{symbol}")]
    assert owner not in gate_references(module, "".join(lines)).get(symbol, set())


@pytest.mark.parametrize(
    ("source", "profile", "path"),
    [
        ("ui", "standard", "web_ingress"),
        ("draft", "standard", "web_ingress"),
        ("ui", "skill_builder", "other_web_ingress"),
        ("unknown", "standard", "other_web_ingress"),
    ],
)
def test_input_path_uses_conversation_source_and_runtime(
    source: str, profile: str, path: str
) -> None:
    assert web_input_path(source, profile) == path


@pytest.mark.parametrize("enabled", [False, True])
async def test_room_has_no_private_intake_or_private_read_policy(
    db: AsyncSession, enabled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", enabled)
    context = unit_context(uuid4())
    room = Conversation(
        id=uuid4(), tenant_id=context.tenant_id, org_id=context.org_id, source="room"
    )
    assert await prepare_web_intake(db, context, room, _wire(room.id)) == (None, False)
    assert await resolve_web_read_policy(db, room, context) == (False, None)


async def test_inspected_private_message_cannot_queue_room_work(db: AsyncSession) -> None:
    # Use the same owner, physical conversation, payload and real private proof.
    # The conversation's current source must still close the private queue.
    context = unit_context(TEST_USER_ID)
    conversation = await seed_conversation(db)
    post = UserMessage(
        conversation.id,
        context,
        "private-request",
        {"messages": [{"role": "user", "id": "private-message", "content": "test"}]},
        [],
    )
    policy = GatePolicy(context.tenant_id, mode="enforce")
    _, proof = await admit(policy, *inbox_gate_value(post))
    assert proof.inspection_status == "complete"
    conversation.source = "room"
    await db.commit()

    with pytest.raises(HTTPException) as refused:
        await post_to_inbox(db, post, admitted=proof, policy_version=policy.version)
    assert refused.value.status_code == 404
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0


@pytest.fixture
async def bound_assignment(db: AsyncSession) -> tuple[ExecutionRows, RoomExecutionContext, UUID]:
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    graph = await seed_graph(db, conversations=1)
    tenant = await db.get(Tenant, graph.context.tenant_id)
    agent = await db.get(Agent, graph.agent_id)
    assert tenant is not None and agent is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
    await db.flush()
    rows = await seed_room_execution(db, actor=graph.context, agent=agent)
    await db.commit()
    execution = await room_context_for_run(db, rows.run.id, actor=graph.context, authz=authz)
    await db.commit()
    return rows, execution, graph.conversation_ids[0]


async def test_room_assignment_cannot_send_a_personal_conversation_message(
    db: AsyncSession,
    bound_assignment: tuple[ExecutionRows, RoomExecutionContext, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    rows, _, personal_id = bound_assignment
    post = AgentInput(
        personal_id,
        rows.actor,
        "conversation_message",
        "synthetic sender check",
        "room-sender",
        InputSender(conversation_id=rows.conversation.id, run_id=rows.run.id),
    )
    with pytest.raises(HTTPException) as refused:
        await admit_inbox_post(db, post)
    assert refused.value.status_code == 404
    assert await db.scalar(select(func.count()).select_from(ConversationRunSteer)) == 0
    assert (
        await db.scalar(
            select(func.count())
            .select_from(ConversationRunInput)
            .where(ConversationRunInput.conversation_id == personal_id)
        )
        == 0
    )


async def test_private_direct_input_rejected_even_with_room_authority(
    db: AsyncSession, bound_assignment: tuple[ExecutionRows, RoomExecutionContext, UUID]
) -> None:
    rows, execution, _ = bound_assignment
    post = StartedInput(
        rows.run,
        execution,
        "direct-private",
        {"messages": [{"role": "user", "content": "test"}]},
        [],
    )
    with pytest.raises(GateRejected) as refused:
        await admit_inbox_post(db, post)
    assert refused.value.reason is GateReason.INVALID_ADMISSION
    assert (
        await db.scalar(
            select(func.count())
            .select_from(ConversationRunInput)
            .where(ConversationRunInput.client_request_id == "direct-private")
        )
        == 0
    )


@pytest.mark.parametrize("minted", [False, True], ids=["personal-actor", "room-context"])
@pytest.mark.parametrize("explicit_proof", [False, True], ids=["compatibility", "valid-preview"])
async def test_private_preview_cannot_create_a_room_run(
    db: AsyncSession,
    bound_assignment: tuple[ExecutionRows, RoomExecutionContext, UUID],
    minted: bool,
    explicit_proof: bool,
) -> None:
    rows, execution, _ = bound_assignment
    request = OwnedExecutionRequest(
        conversation_id=rows.conversation.id,
        root_agent_id=rows.agent.id,
        context=execution if minted else rows.actor,
        source="chat",
        input_preview="private preview",
    )
    if explicit_proof:
        # A preview does not encode room membership or the assignment's input receipt.
        scope, value = _preview_value(replace(request, context=rows.actor))
        admission = accept_owned_execution(db, request, admitted=admit_unenforced(scope, value))
    else:
        admission = admit_chat_execution(db, request)
    with pytest.raises((AppError, HTTPException)) as refused:
        await admission
    error = refused.value
    assert (error.status if isinstance(error, AppError) else error.status_code) == 404
    assert list(
        await db.scalars(
            select(ConversationRun.id).where(
                ConversationRun.conversation_id == rows.conversation.id
            )
        )
    ) == [rows.run.id]


async def test_room_lock_requires_a_separate_input_admission_to_create_a_run(
    db: AsyncSession, bound_assignment: tuple[ExecutionRows, RoomExecutionContext, UUID]
) -> None:
    rows, execution, _ = bound_assignment
    proof = await acquire_execution_proof(
        db, execution, root_agent_id=rows.agent.id, conversation_ids=(rows.conversation.id,)
    )
    assert proof.covers_conversation(rows.conversation.id)
    with pytest.raises(AppError) as refused:
        await create_run_from_locked_proof(
            db,
            proof,
            conversation_id=rows.conversation.id,
            agent_id=rows.agent.id,
            context=execution,
            source="chat",
            input_preview="private preview",
        )
    assert refused.value.status == 404
    assert list(
        await db.scalars(
            select(ConversationRun.id).where(
                ConversationRun.conversation_id == rows.conversation.id
            )
        )
    ) == [rows.run.id]


async def test_private_or_later_attempt_cannot_open_a_room_resume_command(
    db: AsyncSession, bound_assignment: tuple[ExecutionRows, RoomExecutionContext, UUID]
) -> None:
    rows, first, _ = bound_assignment
    next_attempt = await next_room_attempt(db, rows)
    await db.commit()
    second = await room_context_for_run(db, next_attempt.run.id, actor=rows.actor)
    assert second.binding_id == first.binding_id and second.conversation_id == first.conversation_id
    assert second.assignment_id != first.assignment_id

    child_id = uuid4()
    original, private, rotated = [
        command_identity(
            context,
            conversation_id=rows.conversation.id,
            run_id=child_id,
            source="resume",
            parent_run_id=rows.run.id,
            checkpoint_id=None,
        )
        for context in (first, rows.actor, second)
    ]
    body = {"respond": {"type": "reject"}}
    blob = await admit_private_delivery(db, original, body)
    assert await open_delivery(db, original, blob) == body
    for other in (private, rotated):
        with pytest.raises(InvalidDelivery):
            await open_delivery(db, other, blob)


def test_legacy_queue_proof_restores_no_inspected_policy() -> None:
    context = unit_context(uuid4())
    scope = GateScope.from_context(context, uuid4(), "inbox", "chat", path="other_web_ingress")
    row = ConversationRunInput(
        conversation_id=scope.conversation_id, user_id=context.user_id, source="chat"
    )
    proof = admit_unenforced(scope, {"text": "old private input"})
    pin_admission_guardrails(row, proof)
    assert row.admission_inspection_status == "not_required"
    assert admission_policy_for_input(row, context) is None


def test_private_cursor_expires_on_changed_visibility_or_policy() -> None:
    thread = Conversation(id=uuid4())
    policy = GatePolicy(uuid4(), "enforce")
    visible = ChildVisibility(False, frozenset({"tool-one"}), frozenset())

    def scope(visibility: ChildVisibility, output: GatePolicy | None) -> CursorScope:
        return cursor_scope_for(
            thread,
            "public-run",
            None,
            "1",
            None,
            visibility,
            frozenset(),
            None,
            (),
            output_policy=output,
        )

    original = scope(visible, policy)
    cursor = frame_cursor(original, ordinal=1, frame=0, source_id="event", generation=None)
    assert parse_cursor(cursor, original).ordinal == 1
    for changed in (
        scope(replace(visible, tool_call_ids=frozenset()), policy),
        scope(visible, replace(policy, output_hold="complete")),
        scope(visible, None),
    ):
        with pytest.raises(InvalidReadCursor):
            parse_cursor(cursor, changed)
