import json
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import settings
from app.models.document_generation_output import DocumentGenerationOutput
from app.services.artifact_service import ArtifactDeltaRecorder, ArtifactRuntimeContext
from app.services.artifact_storage import LocalArtifactStorageBackend
from app.services.document_studio import SKILLS, publish, sources
from app.services.document_studio.models import Draft
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession


def sample(slug: str):
    root = Path(__file__).parents[1] / "app/seed/system_skill_packages"
    content = (root / slug / "SKILL.md").read_text()
    code = content.split("```json\n")[1].split("\n```")[0]
    payload = json.loads(code)
    for key in ("image", "detail_image"):
        payload["document"].pop(key, None)
    draft = Draft.model_validate(payload)
    assert draft.document.kind == SKILLS[slug]
    return draft


@pytest.fixture
def enabled(tmp_path, monkeypatch):
    for name, value in {
        "artifact_revisions": True,
        "document_editor_enabled": True,
        "document_sheet_charts_enabled": True,
        "document_slide_charts_enabled": True,
        "document_engine_image": os.getenv("TEST_DOCUMENT_ENGINE_IMAGE") or "sha256:" + "c" * 64,
        "document_hangul_image": os.getenv("TEST_HANGUL_IMAGE") or "sha256:" + "d" * 64,
        "app_env": "dev",
        "artifact_storage_dir": str(tmp_path / "objects"),
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(publish, "async_session", TestSession)
    monkeypatch.setattr(publish.document_engine.shutil, "which", lambda cmd: cmd)
    out = tmp_path / "outputs"
    out.mkdir()
    return out


async def produce(root, cid, agent, slug):
    org = unit_context(TEST_USER_ID)
    ctx = ArtifactRuntimeContext(
        conversation_id=cid, org_context=org, agent_id=agent, assistant_msg_id=slug, output_dir=root
    )
    doc = sample(slug)
    raw = doc.model_dump_json()
    result = await publish.publish(org, cid, slug, root, slug, raw)
    assert not result.startswith("Error"), result
    assert json.loads(result)["file"] == doc.title + "." + doc.document.kind
    assert await publish.publish(org, cid, slug, root, slug, raw) == result
    for i in range(2):
        recorder = ArtifactDeltaRecorder(
            session_factory=TestSession, context=ctx, storage=LocalArtifactStorageBackend()
        )
        await recorder.prepare()
        events = await recorder.collect_after_tool_result(
            tool_name="execute_in_skill", tool_call_id="prep"
        )
        assert len(events) == 1 - i
    async with TestSession() as db:
        return (
            await db.scalars(
                select(DocumentGenerationOutput).where(DocumentGenerationOutput.run_id == slug)
            )
        ).one()


async def revise(client, item, where, value):
    prefix = f"/api/artifacts/{item.artifact_id}"
    response = await client.get(f"{prefix}/edit-fields?version_id={item.version_id}")
    assert response.status_code == 200, response.text
    info = response.json()
    (target,) = [f for f in info["fields"] if where(f)]
    edit = {"index": target["index"], "before": target["value"], "after": value}
    request = {
        "request_id": str(uuid.uuid4()),
        "base_version_id": info["version_id"],
        "base_sha256": info["sha256"],
        "changes": [edit],
    }
    review = await client.post(prefix + "/field-proposals", json=request)
    assert review.status_code == 202, review.text
    row = review.json()
    reply = await client.post(
        f"{prefix}/proposals/{row['proposal_id']}/commit",
        json={k: row[k] for k in ("request_id", "base_version_id", "digest")},
    )
    assert reply.status_code == 201, reply.text
    return reply.json()["version_id"]


async def test_shared_inputs_cannot_cross_chat_or_silently_change(enabled, client):
    cid, agent = await seed_artifact_conversation()
    org = unit_context(TEST_USER_ID)
    sheet = await produce(enabled, cid, agent, "xlsx-studio")
    assert sheet.generator_build == "xlsx-studio/1.0.0"
    other, _ = await seed_artifact_conversation()
    report = sample("hwpx-studio")
    async with TestSession() as db:
        with pytest.raises(sources.SourceError):
            await sources.load(db, org, other, report, lock=False)
        snapshot, _ = await sources.load(db, org, cid, report, lock=False)
    assert snapshot.sheet and not snapshot.sheet.total
    latest = await revise(client, sheet, lambda f: f["kind"] == "total", "on")
    async with TestSession() as db:
        with pytest.raises(sources.SourceError, match="바뀌"):
            await sources.recheck(db, org, cid, snapshot)
        newer, _ = await sources.load(db, org, cid, report, lock=False)
    assert newer.sheet and newer.sheet.total
    assert str(next(iter(newer.sources.values())).version) == latest
    wrong = await publish.publish(org, cid, "pptx-studio", enabled, "new", report.model_dump_json())
    assert wrong.startswith("Error")
    assert not list(enabled.glob("*.hwpx"))


@pytest.mark.skipif(
    not os.getenv("TEST_HANGUL_IMAGE") or not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"),
    reason="Both isolated engines",
)
async def test_publish_read_latest_and_record_sources(enabled, client):
    cid, agent = await seed_artifact_conversation()
    sheet = await produce(enabled, cid, agent, "xlsx-studio")
    v2 = await revise(client, sheet, lambda f: f.get("address") == "B6", "91")
    report = await produce(enabled, cid, agent, "hwpx-studio")
    assert [r["version"] for r in report.validation["source_versions"]] == [v2]
    h2 = await revise(client, report, lambda f: f["value"] == "방문 빈도", "재방문율")
    deck = await produce(enabled, cid, agent, "pptx-studio")
    assert {r["version"] for r in deck.validation["source_versions"]} == {v2, h2}
    res = await client.get(
        f"/api/artifacts/{deck.artifact_id}/edit-fields?version_id={deck.version_id}"
    )
    values = {(f["slide"], f["value"]) for f in res.json()["fields"]}
    assert (4, "91") in values and (5, "재방문율") in values
    assert (4, "85") not in values and (5, "방문 빈도") not in values


async def test_skill_accepts_only_its_own_virtual_draft(enabled, monkeypatch):
    from unittest.mock import AsyncMock

    from app.agent_runtime.skill_executor import _create_skill_execute_tool
    from app.marketplace.skill_runtime import build_skill_runtime_context
    from app.services import verified_skill
    from tests.test_runtime_isolation import (
        _make_cfg,
        _seed_skill_on_disk,
        _skill_descriptor_dict,
        tool_coroutine,
    )

    cid, _ = await seed_artifact_conversation()
    slug = "xlsx-studio"
    monkeypatch.setattr(
        "app.services.skill_usage_service.record_chat_execution_nonfatal", AsyncMock()
    )
    src = _seed_skill_on_disk(enabled, slug=slug)
    (src / "scripts/prepare.py").write_bytes(verified_skill.SCRIPT.read_bytes())
    cfg = _make_cfg(
        thread_id=str(cid),
        user_id=str(TEST_USER_ID),
        skills=[_skill_descriptor_dict(uuid.uuid4(), slug, src)],
    )
    ctx = build_skill_runtime_context(cfg, data_dir=enabled)
    ctx.goal_sandbox_run_id = "run"
    assert ctx.output_dir and slug in ctx.studio_publishers
    work = ctx.output_dir / ".moldy-work"
    work.mkdir(parents=True)
    (work / "table.json").write_text(sample(slug).model_dump_json())
    execute = tool_coroutine(_create_skill_execute_tool(ctx))

    async def run(target):
        return await execute(
            skill_directory=f"/runtime/{cid}/skills/{slug}",
            command=f"python scripts/prepare.py --input {target}",
        )

    for prefix in [f"/conversations/{uuid.uuid4()}/", f"/conversations/{cid}/../", "/tmp/"]:
        assert (await run(prefix + ".moldy-work/table.json")).startswith("Error")
    assert not list(ctx.output_dir.glob("*.xlsx"))
    (ctx.output_dir / "old.xlsx").write_bytes(b"old")
    for target in (f"/conversations/{cid}/.moldy-work/table.json", ".moldy-work/table.json"):
        info, files = (await run(target)).split("\n\nOUTPUT_FILES: ")
        assert json.loads(info)["checked"]
        assert files == "지역별 이용 현황.xlsx"
    review = {"published": False, "review": "a" * 64}
    ctx.studio_publishers[slug] = AsyncMock(return_value=json.dumps(review))
    assert json.loads(await run(".moldy-work/table.json")) == review
    ctx.recheck = AsyncMock()
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    host = AsyncMock(side_effect=AssertionError("unexpected host execution"))
    monkeypatch.setattr("app.agent_runtime.skill_executor._run_on_host", host)
    assert "sandbox" in await run(".moldy-work/table.json")
    draft = "draft-" + "g" * 32
    assert json.loads(await run(draft)) == review
    assert ctx.recheck.await_count == 2
    host.assert_not_awaited()
    (ctx.descriptors[slug].runtime_storage_path / "scripts/prepare.py").write_text("print('other')")
    assert (await run(draft)).startswith("Error")
    host.assert_not_awaited()
    assert (await run(".moldy-work/table.json")).startswith("Error")


async def test_only_enabled_studios_are_seeded_and_reuse_the_pinned_reader(
    db, tmp_path, enabled, monkeypatch
):
    from app.models.marketplace import MarketplaceVersion
    from app.seed.default_marketplace_skills import seed_default_marketplace_skills
    from app.services.verified_skill import SCRIPT
    from app.storage.paths import resolve_data_path

    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "document_sheet_charts_enabled", False)
    monkeypatch.setattr(settings, "document_slide_charts_enabled", False)
    subset = await seed_default_marketplace_skills(db)
    assert {s.slug for s in subset} & SKILLS.keys() == {"hwpx-studio"}
    monkeypatch.setattr(settings, "document_sheet_charts_enabled", True)
    monkeypatch.setattr(settings, "document_slide_charts_enabled", True)

    async def installed():
        return {
            s.slug: s.latest_version_id
            for s in await seed_default_marketplace_skills(db)
            if s.slug in SKILLS
        }

    versions = await installed()
    assert versions.keys() == SKILLS.keys() and await installed() == versions
    for slug, id_ in versions.items():
        ver = await db.get(MarketplaceVersion, id_)
        assert (
            ver
            and ver.version_label == "1.1.1"
            and ver.payload["artifact_extensions"] == [SKILLS[slug]]
        )
        assert ver.credential_requirements == []
        assert (
            resolve_data_path(ver.storage_path) / "scripts/prepare.py"
        ).read_bytes() == SCRIPT.read_bytes()


@pytest.mark.parametrize("scope", ["private", "room", "different_actor"])
def test_studio_publishers_belong_only_to_private_chat_initiator(enabled, scope):
    from unittest.mock import Mock

    from app.authz.room_execution_context import RoomExecutionContext
    from app.marketplace.skill_runtime import build_skill_runtime_context
    from tests.test_runtime_isolation import (
        _make_cfg,
        _seed_skill_on_disk,
        _skill_descriptor_dict,
    )

    cfg = _make_cfg(
        thread_id=str(uuid.uuid4()),
        user_id=str(TEST_USER_ID),
        skills=[
            _skill_descriptor_dict(uuid.uuid4(), slug, _seed_skill_on_disk(enabled, slug=slug))
            for slug in SKILLS
        ],
    )
    if scope == "room":
        cfg.org_context = Mock(
            spec=RoomExecutionContext, user_id=TEST_USER_ID, tenant_id=cfg.org_context.tenant_id
        )
        assert cfg.room_execution is not None
    elif scope == "different_actor":
        cfg.credential_subject_user_id = str(uuid.uuid4())
    ctx = build_skill_runtime_context(cfg, data_dir=enabled)
    assert set(ctx.descriptors) == SKILLS.keys()
    assert set(ctx.studio_publishers) == (set(SKILLS) if scope == "private" else set())
    assert ctx.requires_sandbox is (scope == "room")


async def test_author_review_binds_bytes_inputs_code_and_run(enabled, monkeypatch):
    import io

    from xlsxwriter import Workbook

    from app.services.document_studio import authored

    cid, agent = await seed_artifact_conversation()
    ctx = unit_context(TEST_USER_ID)
    work = enabled / ".moldy-work"
    work.mkdir(exist_ok=True)
    (work / "build.py").write_text("print(1)")
    monkeypatch.setattr(settings, "document_studio_image", "sha256:" + "b" * 64)
    monkeypatch.setattr(settings, "jwt_secret", "test-only")
    monkeypatch.setattr(authored, "async_session", TestSession)
    job = {"studio": 2, "title": "월간 비교", "kind": "xlsx", "program": "build.py", "inputs": []}
    calls = []

    async def isolated(action, source, target, data, *, assets):
        assert (action, source, target, assets) == ("author", "xlsx", "studio", {})
        calls.append(data)
        file = io.BytesIO()
        book = Workbook(file)
        page = book.add_worksheet("월별")
        book.add_worksheet("원자료")
        for i in range(12):
            page.write_row(i, 0, [i] * 9)
        book.close()
        return file.getvalue()

    monkeypatch.setattr(publish.document_engine, "run", isolated)

    async def send(**changes):
        return await publish.publish(
            ctx, cid, "xlsx-studio", enabled, "build", json.dumps({**job, **changes})
        )

    for bad in ("../build.py", "/tmp/build.py"):
        assert (await send(program=bad)).startswith("Error:")
    assert (await send(inputs=["../private.xlsx"])).startswith("Error:")
    result = json.loads(await send())
    assert not result["published"]
    assert result["structure"]["sheets"] == 2 and result["structure"]["cells"] == 108
    assert not list(enabled.glob("*.xlsx"))
    job["review"] = result["review"]
    reviewed = work / (result["review"] + ".preview")
    data = reviewed.read_bytes()
    reviewed.write_bytes(b"other file")
    assert (await send()).startswith("Error:")
    reviewed.write_bytes(data)
    (work / "build.py").write_text("print(2)")
    assert (await send()).startswith("Error:")
    (work / "build.py").write_text("print(1)")
    assert (await send(title="다른 이름")).startswith("Error:")
    assert json.loads(await send())["published"]
    assert json.loads(await send())["published"]
    assert calls == [b"print(1)"]
    assert (enabled / "월간 비교.xlsx").read_bytes() == data
    context = ArtifactRuntimeContext(
        conversation_id=cid,
        org_context=ctx,
        agent_id=agent,
        assistant_msg_id="build",
        output_dir=enabled,
    )
    recorder = ArtifactDeltaRecorder(
        session_factory=TestSession, context=context, storage=LocalArtifactStorageBackend()
    )
    await recorder.prepare()
    events = await recorder.collect_after_tool_result(
        tool_name="execute_in_skill", tool_call_id="create"
    )
    assert len(events) == 1
    async with TestSession() as db:
        record = (
            await db.scalars(
                select(DocumentGenerationOutput).where(DocumentGenerationOutput.run_id == "build")
            )
        ).one()
        assert record.generator_build == "xlsx-studio/2.0.0"
        assert record.validation["structure_checked"] and "spec_checked" not in record.validation


def test_author_code_never_uses_shared_engine_socket(enabled, monkeypatch):
    engine = publish.document_engine
    monkeypatch.setattr(settings, "document_studio_image", "sha256:" + "a" * 64)
    assert engine.enabled("studio")
    monkeypatch.setattr(settings, "document_engine_socket_dir", "/engine")
    assert not engine.enabled("studio")
    monkeypatch.setattr(settings, "document_engine_socket_dir", "")
    monkeypatch.setattr(settings, "app_env", "production")
    assert not engine.enabled("studio")


async def test_legacy_generated_picture_keeps_its_masked_alias_through_review(enabled):
    import time
    from datetime import timedelta

    from app.models.conversation_artifact import ConversationArtifact

    cid, agent = await seed_artifact_conversation()
    org = unit_context(TEST_USER_ID)
    ctx = ArtifactRuntimeContext(
        conversation_id=cid,
        org_context=org,
        agent_id=agent,
        assistant_msg_id="created",
        output_dir=enabled,
    )
    timestamp = str(time.time_ns())
    name = "image-" + timestamp + ".png"
    alias = "image-" + timestamp[:4] + "[RRN_MASKED]" + timestamp[-2:] + ".png"
    recorder = ArtifactDeltaRecorder(
        session_factory=TestSession, context=ctx, storage=LocalArtifactStorageBackend()
    )
    await recorder.prepare()
    payload = b"\x89PNG\r\n\x1a\nphoto"
    (enabled / name).write_bytes(payload)
    events = await recorder.collect_after_tool_result(
        tool_name="execute_in_skill", tool_call_id="photo"
    )
    assert len(events) == 1
    other, _ = await seed_artifact_conversation()
    async with TestSession() as db:
        for lock in (False, True):
            refs, blobs = await sources.read_inputs(db, org, cid, {alias}, lock=lock)
            assert blobs == {alias: payload}
            assert set(refs) == {alias}
        with pytest.raises(sources.SourceError):
            await sources.read_inputs(db, org, cid, {alias}, lock=False, legacy=True)
        for room, names in [
            (other, {alias}),
            (cid, {"image-[RRN_MASKED].png"}),
            (cid, {alias, name}),
            (cid, {"image-*.png"}),
        ]:
            with pytest.raises(sources.SourceError):
                await sources.read_inputs(db, org, room, names, lock=True)
        item = await db.get(ConversationArtifact, refs[alias].artifact)
        assert item is not None
        item.source_tool_name = "write_file"
        await db.commit()
        with pytest.raises(sources.SourceError):
            await sources.read_inputs(db, org, cid, {alias}, lock=True)
        item.source_tool_name = "execute_in_skill"
        item.created_at += timedelta(days=3)
        await db.commit()
        with pytest.raises(sources.SourceError):
            await sources.read_inputs(db, org, cid, {alias}, lock=True)
        item.created_at -= timedelta(days=3)
        await db.commit()
    second = (
        "image-" + timestamp[:14] + str((int(timestamp[14]) + 1) % 10) + timestamp[15:] + ".png"
    )
    await recorder.prepare()
    (enabled / second).write_bytes(payload + b"2")
    await recorder.collect_after_tool_result(tool_name="execute_in_skill", tool_call_id="other")
    async with TestSession() as db:
        with pytest.raises(sources.SourceError):
            await sources.read_inputs(db, org, cid, {alias}, lock=True)
        _, raw = await sources.read_inputs(db, org, cid, {name}, lock=True)
        assert raw == {name: payload}

    await recorder.prepare()
    (enabled / name).write_bytes(payload + b"3")
    await recorder.collect_after_tool_result(tool_name="execute_in_skill", tool_call_id="revised")
    async with TestSession() as db:
        _, raw = await sources.read_inputs(db, org, cid, {name}, lock=True)
        assert raw == {name: payload + b"3"}
        candidate = await db.get(ConversationArtifact, refs[alias].artifact)
        assert candidate is not None
        assert candidate.current_version_id != refs[alias].version
        other_item, _ = await sources.read_inputs(db, org, cid, {second}, lock=True)
        other_image = await db.get(ConversationArtifact, other_item[second].artifact)
        assert other_image is not None
        other_image.source_tool_name = "write_file"
        await db.commit()
        with pytest.raises(sources.SourceError):
            await sources.read_inputs(db, org, cid, {alias}, lock=True)
