import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models.conversation_artifact import ArtifactVersion
from app.services.artifact_service import ArtifactDeltaRecorder, ArtifactRuntimeContext
from app.services.artifact_storage import LocalArtifactStorageBackend
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "app/seed/system_skill_packages"
    / "markdown-document/scripts/generate.py"
)
BODY = "\ufeff# 공지\r\n담당자 이서준 🤝\r\n[참고][ref]\r\n[ref]: ./안내.pdf\r\n"


def generate(root, text=BODY, filename="공지.md", run_id="my-run"):
    work = root / ".moldy-work"
    work.mkdir(exist_ok=True)
    (work / "draft.json").write_text(json.dumps({"markdown": text}))
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--input", ".moldy-work/draft.json", "--output", filename],
        cwd=root,
        capture_output=True,
        text=True,
        env={**os.environ, "OUTPUTS_DIR": str(root), "MOLDY_DOCUMENT_RUN": run_id},
    )


def test_draft_never_overwrites_a_prior_file(tmp_path):
    assert generate(tmp_path, "  ").returncode != 0
    assert not (tmp_path / "공지.md").exists()
    assert generate(tmp_path, filename="../notice.md").returncode != 0
    assert generate(tmp_path).returncode == 0
    assert generate(tmp_path, "달라진 값").returncode != 0
    assert (tmp_path / "공지.md").read_bytes() == BODY.encode()


@pytest.mark.asyncio
async def test_recover_registration_after_move_and_after_commit(tmp_path, client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    cid, agent = await seed_artifact_conversation()
    out = tmp_path / "outputs"
    out.mkdir()
    ctx = ArtifactRuntimeContext(
        conversation_id=cid,
        org_context=unit_context(TEST_USER_ID),
        agent_id=agent,
        assistant_msg_id="my-run",
        output_dir=out,
    )

    def recorder():
        return ArtifactDeltaRecorder(
            session_factory=TestSession, context=ctx, storage=LocalArtifactStorageBackend()
        )

    first = recorder()
    await first.prepare()
    assert generate(out).returncode == 0
    restarted = recorder()
    await restarted.prepare()
    events = await restarted.collect_after_tool_result(
        tool_name="execute_in_skill", tool_call_id="retry"
    )
    assert len(events) == 1
    assert events[0]["version_number"] == 1
    assert events[0]["display_name"] == "공지.md"
    assert generate(out).returncode == 0
    assert (
        await first.collect_after_tool_result(tool_name="execute_in_skill", tool_call_id="late")
        == []
    )
    current = (await client.get(f"/api/conversations/{cid}/artifacts")).json()
    assert len(current) == 1
    assert (
        await client.get(f"/api/artifacts/{current[0]['id']}/download")
    ).content == BODY.encode()
    async with TestSession() as db:
        assert await db.scalar(select(func.count()).select_from(ArtifactVersion)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["tamper", "cancel"])
async def test_reject_invalid_or_canceled_publish(tmp_path, failure):
    from app.models.conversation_run import ConversationRun
    from app.services.conversation_run_fence import (
        RunOwnershipLost,
        claim_run_owner,
        run_fence_scope,
    )

    cid, agent = await seed_artifact_conversation()
    org = unit_context(TEST_USER_ID)
    async with TestSession() as db:
        run = ConversationRun(
            conversation_id=cid,
            agent_id=agent,
            user_id=org.user_id,
            tenant_id=org.tenant_id,
            org_id=org.org_id,
            source="chat",
            status="running",
            is_active=True,
        )
        db.add(run)
        await db.flush()
        owner = claim_run_owner(run, "worker")
        await db.commit()
        run_id = str(run.id)
    out = tmp_path / "out"
    out.mkdir()
    with run_fence_scope(owner):
        rec = ArtifactDeltaRecorder(
            session_factory=TestSession,
            context=ArtifactRuntimeContext(cid, org, agent, run_id, out),
            storage=LocalArtifactStorageBackend(tmp_path / "objects"),
        )
        await rec.prepare()
        assert generate(out, run_id=run_id).returncode == 0
        if failure == "cancel":
            async with TestSession() as db:
                run.status = "canceling"
                db.add(run)
                await db.commit()
        else:
            (out / "공지.md").write_text("수정된 초안")
        with pytest.raises(RunOwnershipLost if failure == "cancel" else ValueError):
            await rec.collect_after_tool_result(tool_name="execute_in_skill", tool_call_id="late")
    async with TestSession() as db:
        assert await db.scalar(select(func.count()).select_from(ArtifactVersion)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx", "hwpx", "word_tables"])
async def test_verified_skill_recovers_binary_once(tmp_path, client, monkeypatch, kind):
    from app.config import settings
    from app.models.document_generation_output import DocumentGenerationOutput
    from app.services import verified_skill
    from tests.test_office_generation import SPECS

    office = os.getenv("TEST_DOCUMENT_ENGINE_IMAGE")
    hangul = os.getenv("TEST_HANGUL_IMAGE")
    if not office or not hangul:
        pytest.skip("Two isolated images required")
    for k, v in {
        "document_engine_image": office,
        "document_hangul_image": hangul,
        "app_env": "dev",
        "document_editor_enabled": True,
        "artifact_revisions": True,
        "artifact_storage_dir": str(tmp_path / "objects"),
    }.items():
        monkeypatch.setattr(settings, k, v)
    cid, agent = await seed_artifact_conversation()
    out = tmp_path / "outputs"
    out.mkdir()
    ctx = ArtifactRuntimeContext(
        conversation_id=cid,
        org_context=unit_context(TEST_USER_ID),
        agent_id=agent,
        assistant_msg_id="my-run",
        output_dir=out,
    )
    document = next(
        (d for d in SPECS if d["kind"] == kind), {"kind": "hwpx", "paragraphs": ["문서 확인"]}
    )
    if kind == "word_tables":
        kind = "docx"
        document = next(d for d in SPECS if d.get("tables"))
    draft = json.dumps({"title": "검수 문서", "document": document})
    assert not (await verified_skill.publish(out, "my-run", draft)).startswith("Error")
    target = out / ("검수 문서." + kind)
    actual = target.read_bytes()
    assert not (await verified_skill.publish(out, "my-run", draft)).startswith("Error")
    assert (await verified_skill.publish(out, "my-run", draft + " ")).startswith("Error")
    assert (await verified_skill.publish(out, "other-run", draft)).startswith("Error")
    assert target.read_bytes() == actual
    for i in range(2):
        recorder = ArtifactDeltaRecorder(
            session_factory=TestSession, context=ctx, storage=LocalArtifactStorageBackend()
        )
        await recorder.prepare()
        events = await recorder.collect_after_tool_result(
            tool_name="execute_in_skill", tool_call_id="publish"
        )
        assert len(events) == 1 - i
    async with TestSession() as db:
        receipt = (await db.scalars(select(DocumentGenerationOutput))).one()
        assert receipt.validation["format"] == kind
        assert (
            await client.get(f"/api/artifacts/{receipt.artifact_id}/download")
        ).content == actual
