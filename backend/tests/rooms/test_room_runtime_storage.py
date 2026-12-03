"""A binding's conversation is the namespace for files, skills, offload and checkpoints."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import skill_executor
from app.agent_runtime.checkpoint_seed import capture_checkpoint_seed
from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
from app.agent_runtime.identity import make_agent_runtime_name
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.lease_snapshot_backend import LeaseSnapshotBackend
from app.agent_runtime.prepared_run_input_builder import (
    PreparedRunSources,
    build_preparation_inputs,
)
from app.agent_runtime.room_result_files import RoomResultFiles
from app.agent_runtime.runtime import shared_memo
from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_preparation_bindings import _runtime_preparation_bindings
from app.agent_runtime.runtime_preparation_support import scoped_runtime_backend_impl
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import recheck_room_execution, room_context_for_run
from app.authz.service import AuthzService
from app.config import settings
from app.database import tenant_session
from app.dependencies import CurrentUser
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, build_skill_runtime_context
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.services.conversation_stream_persistence import build_artifact_recorder
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_executor import _cfg
from tests.tool_helpers import tool_coroutine


@pytest.fixture
async def room_cfg(db: AsyncSession) -> AgentConfig:
    rows = await seed_unit_room_execution(db)
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    await db.commit()
    room = await room_context_for_run(db, rows.run.id, actor=rows.actor, authz=authz)
    return replace(
        _cfg(),
        org_context=room,
        thread_id=str(room.conversation_id),
        agent_id=str(room.agent_id),
        user_id=str(room.user_id),
        agent_owner_user_id=str(room.agent_owner_user_id),
        caller_user_id=str(room.user_id),
        credential_subject_user_id=str(room.credential_subject_user_id),
        identity_mode=room.identity_mode,
        agent_runtime_name=make_agent_runtime_name(room.agent_id),
        model_id=str(rows.agent.model_id or uuid4()),
    )


@pytest.mark.parametrize("prepared", [False, True])
def test_only_private_runs_index_their_output_dir(
    room_cfg: AgentConfig, tmp_path: Path, prepared: bool
) -> None:
    room = room_cfg.room_execution
    assert room is not None
    output = tmp_path / "lease-output" if prepared else None
    requester = CurrentUser(room.user_id, "requester@example.test", "Requester")
    assert (
        build_artifact_recorder(
            conversation_id=room.conversation_id,
            cfg=room_cfg,
            user=requester,
            run_id=str(uuid4()),
            output_dir=output,
        )
        is None
    )

    personal_id = uuid4()
    personal = replace(
        room_cfg,
        thread_id=str(personal_id),
        org_context=OrgContext(room.org_id, room.tenant_id, room.user_id),
    )
    recorder = build_artifact_recorder(
        conversation_id=personal_id,
        cfg=personal,
        user=requester,
        run_id=str(uuid4()),
        output_dir=output,
    )
    assert recorder is not None
    assert (
        recorder.context.output_dir
        == (output or Path(settings.conversation_output_dir) / str(personal_id)).resolve()
    )


def _write(data: Path, path: str, text: str) -> None:
    destination = data / path.lstrip("/")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text)


@pytest.mark.usefixtures("room_share_sessions")
@pytest.mark.parametrize("governed", [True, False])
async def test_root_and_child_file_tools_and_bulk_read_only_the_binding(
    room_cfg: AgentConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, governed: bool
) -> None:
    cfg = room_cfg
    monkeypatch.setattr(shared_memo, "memo_governed", lambda: governed)
    assert cfg.room_execution is not None
    with pytest.raises(ValueError, match="room_run_binding_mismatch"):
        scoped_runtime_backend_impl(
            cfg, run_id=str(uuid4()), data_dir=tmp_path, db_free_actor_id=uuid4()
        )
    backend = scoped_runtime_backend_impl(
        cfg, run_id=str(cfg.room_execution.run_id), data_dir=tmp_path, db_free_actor_id=uuid4()
    )
    own = f"/conversations/{cfg.thread_id}/notes.txt"
    memo = f"/agents/{cfg.agent_id}/AGENTS.md"
    foreign = [f"/conversations/{uuid4()}/notes.txt" for _ in ("private", "peer")]
    other_memo = f"/agents/{uuid4()}/AGENTS.md"
    for path in [own, memo, *foreign, other_memo]:
        _write(tmp_path, path, path)
    for actor in [backend, backend.for_actor(uuid4()), backend.for_actor("general-purpose")]:
        archive = f"{actor.artifacts_root}/conversation_history/session_{'1' * 32}.md"
        assert actor.project_reference(archive) is None
        denied_paths = [*foreign, other_memo, archive]
        if governed:
            denied_paths.append(memo)
        permissions = build_filesystem_permissions(
            thread_id=cfg.thread_id,
            agent_id=cfg.agent_id,
            user_id=cfg.user_id,
            selected_skill_slugs=[],
            agent_memory_file=not governed,
        )
        fs = _build_moldy_filesystem_middleware(backend=actor, permissions=permissions)
        read = tool_coroutine(next(tool for tool in fs.tools if tool.name == "read_file"))
        runtime = SimpleNamespace(tool_call_id="read")
        assert own in (await read(file_path=own, runtime=runtime)).content
        assert (await actor.adownload_files([own]))[0].content == own.encode()
        for path in denied_paths:
            assert (await read(file_path=path, runtime=runtime)).status == "error"
            assert (await actor.adownload_files([path]))[0].error is not None
            assert (await actor.aupload_files([(path, b"new")]))[0].error is not None
        assert actor.ls("/conversations").error
        assert actor.grep("notes", "/").error
        if not governed:
            assert (await actor.adownload_files([memo]))[0].content == memo.encode()
            assert actor.write(memo, "new").error
            assert actor.edit(memo, memo, "new").error
            assert (await actor.aupload_files([(memo, b"new")]))[0].error


@pytest.mark.usefixtures("room_share_sessions")
async def test_stopped_attempt_cannot_receive_completed_file_read(
    room_cfg: AgentConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = room_cfg.room_execution
    assert ctx is not None and ctx.run_id is not None
    run_id = ctx.run_id

    async def finish_during_read(
        db: AsyncSession, context: RoomExecutionContext, *, safe_filename: str
    ) -> bytes:
        assert safe_filename == "result.txt"
        await recheck_room_execution(db, context, before_tool=True)
        async with tenant_session(context) as writer:
            run = await writer.get_one(ConversationRun, run_id)
            run.status, run.is_active = "canceled", False
            work = await writer.get_one(RoomAssignment, context.assignment_id)
            work.status = "canceled"
            await writer.commit()
        return b"historical private result"

    monkeypatch.setattr("app.services.room_file_candidates.read_generated_file", finish_during_read)
    [download] = await RoomResultFiles(ctx).adownload_files(["/result.txt"])
    assert download.error and download.content is None


async def test_prepared_outputs_and_seed_use_the_bound_conversation(
    room_cfg: AgentConfig, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    other = str(uuid4())
    private_path = f"/conversations/{other}/own.txt"
    _write(data, private_path, "private")
    assert room_cfg.room_execution is not None
    with pytest.raises(ValueError, match="conversation named by its binding"):
        replace(room_cfg, thread_id=other)
    sources = PreparedRunSources(
        cfg=room_cfg,
        model=LeaseModelSpec("openai", "scripted", "test"),
        messages_history=[],
        data_dir=data,
        run_root=tmp_path / "lease",
        run_id=str(room_cfg.room_execution.run_id),
    )
    inputs = build_preparation_inputs(sources, bindings=_runtime_preparation_bindings())
    backend = LeaseSnapshotBackend(
        inputs.snapshot_catalog,
        run_root=inputs.run_root,
        writable_roots=inputs.writable_roots,
        forbidden_root=inputs.forbidden_root,
        artifacts_root=inputs.artifacts_root,
    )
    own_path = f"/conversations/{room_cfg.thread_id}/own.txt"
    assert backend.write(own_path, "room").error is None
    assert (await backend.adownload_files([own_path]))[0].content == b"room"
    assert (await backend.adownload_files([private_path]))[0].error
    assert backend.write(private_path, "new").error
    assert (data / private_path.lstrip("/")).read_text() == "private"
    saver = InMemorySaver()
    private = empty_checkpoint()
    await saver.aput({"configurable": {"thread_id": other, "checkpoint_ns": ""}}, private, {}, {})
    for checkpoint_id in [None, private["id"]]:
        seed = await capture_checkpoint_seed(
            saver, thread_id=inputs.thread_id, checkpoint_id=checkpoint_id, delta_channels=()
        )
        assert not seed.entries
    bound = empty_checkpoint()
    await saver.aput(
        {"configurable": {"thread_id": room_cfg.thread_id, "checkpoint_ns": ""}}, bound, {}, {}
    )
    current = await capture_checkpoint_seed(
        saver, thread_id=inputs.thread_id, checkpoint_id=None, delta_channels=()
    )
    assert current.checkpoint_id == bound["id"]


async def test_room_skill_never_falls_back_to_host_execution(
    room_cfg: AgentConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = build_skill_runtime_context(room_cfg, data_dir=tmp_path)
    skill_dir = ctx.runtime_root / "selected"
    skill_dir.mkdir(parents=True)
    ctx.descriptors["selected"] = SkillRuntimeDescriptor(
        id=uuid4(),
        slug="selected",
        name="Selected",
        description="",
        original_storage_path=skill_dir,
        runtime_storage_path=skill_dir,
    )
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    host = AsyncMock()
    monkeypatch.setattr(skill_executor, "_run_on_host", host)
    execute = tool_coroutine(skill_executor._create_skill_execute_tool(ctx))
    assert "requires an isolated skill sandbox" in await execute("selected", "python tool.py")
    host.assert_not_awaited()
