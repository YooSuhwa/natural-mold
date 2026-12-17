"""Local acceptance lane. D, model and payment endpoint are supplied by the fixture."""

import asyncio
import io
import json
import os
import shutil
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from PIL import Image
from sqlalchemy import select

from app.agent_runtime import skill_dispatch
from app.agent_runtime import skill_images as images
from app.agent_runtime.runtime_policy import ToolApprovalPolicyV1
from app.agent_runtime.skill_approval import PrepareSkills
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.approvals import service as approval
from app.approvals.tool_modes import ToolApprovalPlan
from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import ToolDispatch
from app.config import settings
from app.marketplace import skill_execution_profiles as intake
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, SkillToolContext
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.credential import Credential
from app.models.execution_contract import ChargeLink
from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_execution import SkillPlan, SkillProfile
from app.services import verified_skill
from app.services.artifact_service import ArtifactDeltaRecorder, ArtifactRuntimeContext
from app.services.artifact_storage import LocalArtifactStorageBackend
from app.services.artifacts.file_proposals import read_verified_version
from app.services.document_studio import authored, publish
from app.services.document_studio import chat_draft as drafts
from app.services.execution_contract.identity import digest
from app.skills.package_hash import compute_package_tree_hash
from app.tools import saved_documents
from tests.conftest import TestSession
from tests.execution_contract.test_skill_images import Fixture
from tests.execution_contract.test_skill_plans import enabled_chat, resume_worker
from tests.test_skill_plan_contract import PHOTO, sequence


def verify_pdf(data, name, asks):
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(data)
    pages = 10 if "보고서" in name else 3
    assert len(doc) == pages
    try:
        for index in range(pages):
            page = doc[index]
            try:
                assert page.get_textpage().get_text_bounded().strip()
                thumbnail = page.render(scale=1).to_pil().convert("RGB")
                assert thumbnail.convert("L").getextrema()[0] < 180
                if (folder := os.getenv("TEST_SKILL_PDF_EVIDENCE")) and asks == 1:
                    thumbnail.save(Path(folder) / f"{name}.{index + 1:02}.png")
            finally:
                page.close()
    finally:
        doc.close()


class Pictures(Fixture):
    def __init__(self):
        super().__init__()
        self.sent = {}

    async def send(self, key, request, files):
        assert key not in self.sent and not files
        assert request["prompt"] == PHOTO[len(self.sent)]
        b = io.BytesIO()
        Image.new("RGB", (960, 540), (100 * len(self.sent), 140, 60)).save(b, "PNG")
        receipt = images.Receipt(
            "r" + str(len(self.sent)), Decimal("0.034"), datetime.now(UTC).date(), b.getvalue()
        )
        self.sent[key] = receipt
        return receipt

    async def lookup(self, key):
        self.lookups.append(key)
        return self.sent.get(key)


def materialize(slug, path):
    src = Path("app/seed/system_skill_packages") / slug
    if slug == "diagram-design":
        src = Path(os.environ["TEST_DIAGRAM_PACKAGE"])
        (path / "scripts").mkdir(parents=True)
        for name in ["export_png.py", "self_check.py", "verify-geometry.py"]:
            shutil.copyfile(src / "scripts" / name, path / "scripts" / name)
    else:
        shutil.copytree(src, path)
        if slug.endswith("-studio"):
            (path / "scripts").mkdir()
            shutil.copyfile(verified_skill.SCRIPT, path / "scripts/prepare.py")
    return compute_package_tree_hash(path)


async def attach(db, run, ctx, service, verdicts, slug, adapter, engine):
    path = ctx.runtime_root / slug
    sha = await asyncio.to_thread(materialize, slug, path)
    org = {"user_id": run.user_id, "tenant_id": run.tenant_id, "org_id": run.org_id}
    source = MarketplaceItem(**org, name=slug, slug=slug, resource_type="skill", status="published")
    db.add(source)
    await db.flush()
    version = MarketplaceVersion(
        item_id=source.id,
        version_label="1",
        version_number=1,
        resource_type="skill",
        payload_kind="skill_package",
        content_hash=sha,
    )
    db.add(version)
    await db.flush()
    skill = Skill(
        **org,
        kind="package",
        name=slug,
        slug=slug,
        current_revision_id=uuid4(),
        content_hash=sha,
        source_marketplace_item_id=source.id,
        source_marketplace_version_id=version.id,
    )
    db.add(skill)
    await db.flush()
    db.add(AgentSkillLink(agent_id=run.agent_id, skill_id=skill.id))
    spec = {"adapter": adapter, "adapter_version": 1, "image_digest": engine}
    db.add(
        SkillProfile(
            source_item_id=source.id,
            source_version_id=version.id,
            distribution_sha256=sha,
            installed_sha256=sha,
            hash_version=1,
            spec=spec,
            state="active",
        )
    )
    assert skill.current_revision_id
    verdict = intake.Inspection(
        uuid4(),
        skill.current_revision_id,
        uuid4(),
        "1",
        sha,
        "a" * 64,
        digest(spec),
        "c" * 64,
        "d" * 64,
        "allowed",
        datetime.now(UTC) + timedelta(hours=1),
        (service.binding,) if adapter == "image" else (),
    )
    verdicts[skill.id] = verdict
    ctx.descriptors[slug] = SkillRuntimeDescriptor(
        skill.id,
        slug,
        slug,
        "",
        path,
        path,
        revision_id=skill.current_revision_id,
        source_item_id=source.id,
        source_version_id=version.id,
        installed_sha256=sha,
        inspection_digest=digest(verdict.evidence()),
    )


@pytest.mark.parametrize("asks", [1, 0, 2, 14])
async def test_live_render_and_metered_pair(db, monkeypatch, tmp_path, asks):
    if not all(
        os.getenv("TEST_" + k)
        for k in [
            "STUDIO_IMAGE",
            "PRINT_IMAGE",
            "DIAGRAM_PACKAGE",
            "DIAGRAM_IMAGE",
            "DOCUMENT_ENGINE_IMAGE",
            "HANGUL_IMAGE",
        ]
    ):
        pytest.skip("local isolated document engines and diagram package required")
    service = Pictures()
    lost = []
    if asks == 1:
        put = LocalArtifactStorageBackend.put_file

        async def lose_first_image(self, **kwargs):
            if not lost and kwargs["display_name"].startswith("image-"):
                lost.append(kwargs["display_name"])
                raise OSError("storage unavailable after charge")
            return await put(self, **kwargs)

        monkeypatch.setattr(LocalArtifactStorageBackend, "put_file", lose_first_image)
    for key, value in {
        "artifact_revisions": True,
        "document_editor_enabled": True,
        "document_engine_socket_dir": "",
        "document_sheet_charts_enabled": True,
        "document_slide_charts_enabled": True,
        "document_hangul_pdf_enabled": True,
        "document_engine_image": os.environ["TEST_DOCUMENT_ENGINE_IMAGE"],
        "document_hangul_image": os.environ["TEST_HANGUL_IMAGE"],
        "document_studio_image": service.engine,
        "document_diagram_image": os.environ["TEST_DIAGRAM_IMAGE"],
        "document_print_image": os.environ["TEST_PRINT_IMAGE"],
        "app_env": "dev",
        "data_root": str(tmp_path / "data"),
        "artifact_storage_dir": str(tmp_path / "objects"),
        "skill_internal_auto": True,
        "skill_policy_mode": "enforce",
        "skill_sandbox_enabled": False,
        "skill_image_consent": True,
        "skill_image_providers": [service.name],
    }.items():
        monkeypatch.setattr(settings, key, value)
    for mod in (publish, authored, saved_documents):
        monkeypatch.setattr(mod, "async_session", TestSession)
    run, actor, fence = await enabled_chat(db)
    run.run_source = "CHAT"
    run.metadata_json = {"skill_policy_mode": "enforce"}
    fence = replace(fence, skill_policy_mode="enforce")
    cid = run.conversation_id
    org = fence.tenant
    cred = Credential(
        user_id=run.user_id,
        org_id=run.org_id,
        tenant_id=run.tenant_id,
        definition_key="test",
        name="fixture",
        data_encrypted="stub",
        key_id="fixture",
    )
    db.add(cred)
    await db.flush()
    service.binding = (cred.id, cred.connection_revision)
    assert run.tenant_id
    ctx = SkillToolContext(
        str(cid),
        tmp_path / "out",
        tmp_path / "skills",
        {},
        user_id=run.user_id,
        agent_id=run.agent_id,
        tenant_id=run.tenant_id,
        goal_sandbox_run_id=str(run.id),
    )
    await asyncio.to_thread(ctx.output_dir.mkdir)
    verdicts = {}
    for kind in ("xlsx", "pptx", "hwpx"):
        slug = kind + "-studio"
        ctx.studio_publishers[slug] = partial(publish.publish, org, cid, slug)
        await attach(db, run, ctx, service, verdicts, slug, "studio", service.engine)
    await attach(db, run, ctx, service, verdicts, "image-generation", "image", service.engine)
    await attach(
        db,
        run,
        ctx,
        service,
        verdicts,
        "diagram-design",
        "diagram",
        settings.document_diagram_image,
    )
    await db.commit()

    async def read(db, fence, agent_id, skill):
        return verdicts[skill.id]

    monkeypatch.setattr(intake, "read_inspection", read)
    monkeypatch.setattr(images, "provider_for", lambda _: service)
    tools = {
        t.name: t
        for t in [
            drafts.composer({"xlsx", "pptx", "hwpx", "diagram"}),
            _create_skill_execute_tool(ctx),
            *saved_documents.revision_tools(org, cid, run.id),
        ]
    }

    async def start_recorder(run):
        recorder = ArtifactDeltaRecorder(
            session_factory=TestSession,
            context=ArtifactRuntimeContext(
                conversation_id=cid,
                org_context=org,
                agent_id=run.agent_id,
                assistant_msg_id=str(run.id),
                output_dir=ctx.output_dir,
            ),
            storage=LocalArtifactStorageBackend(),
        )
        await recorder.prepare()
        return recorder

    recorder = await start_recorder(run)
    stream = sequence(cid)
    response = None
    messages = []
    approvals = []
    policy = (
        ToolApprovalPlan(
            path="chat",
            settings=ToolApprovalPolicyV1.model_validate(
                {"tools": {k: {"mode": "always"} for k in ("execute_in_skill", "export_saved_pdf")}}
            ),
        )
        if asks == 14
        else None
    )
    with ExitStack() as stack:
        stack.enter_context(run_fence_scope(fence))
        while True:
            try:
                name, args, n = stream.send(response)
            except StopIteration:
                break
            if name == "compose_studio_draft" and args.get("kind") == "diagram":
                args["code"] = args["code"].replace(
                    'aria-label="접수 후 확인하고 완료">',
                    'aria-labelledby="flow-title flow-desc">'
                    '<title id="flow-title">운영 절차</title>'
                    '<desc id="flow-desc">접수 후 확인하고 완료</desc>',
                )
            call_id = str(uuid4())
            call = {"name": name, "args": args, "id": call_id, "type": "tool_call"}
            messages.append(AIMessage(id=str(uuid4()), content="", tool_calls=[call]))
            print(n, name, flush=True)
            with drafts.chat(str(cid), messages):
                if not n:
                    response = await tools[name].ainvoke(args)
                    if isinstance(response, str):
                        response = json.loads(response)
                    raw = json.dumps(response)
                else:
                    if n == 3 and asks <= 1:
                        result = await images.batch_tool(ctx).ainvoke(
                            {
                                "items": [
                                    {
                                        "prompt": q,
                                        "model": service.model,
                                        "aspect_ratio": "16:9",
                                        "image_size": "1K",
                                        "references": [],
                                    }
                                    for q in PHOTO
                                ]
                            }
                        )
                        assert result["count"] == 2
                        if asks == 0:
                            batch = await images.opened(db, fence, actor)
                            group = await images.items(db, batch)
                            await images.preauthorize(
                                db,
                                fence,
                                batch.batch_id,
                                run.user_id,
                                images.consent_digest(batch, group),
                            )
                            await db.commit()
                    state = await PrepareSkills(tools.values(), policy, None).evaluate(
                        {"messages": messages}
                    )
                    assert state["skill_plans"], state
                    plan = await db.scalar(select(SkillPlan).filter_by(call_id=call_id))
                    expected = asks == 14 or n == 3 and asks >= 1 or n == 4 and asks >= 2
                    assert plan.decision == ("ASK" if expected else "AUTO")
                    print("decision", plan.decision, plan.reasons)
                    if expected:
                        action = {"name": name, "args": args}
                        if plan.plan["quote"]:
                            action.update(
                                cost_required=True,
                                cost_preview=await images.preview(
                                    db, plan.plan["quote"], plan.expires_at
                                ),
                            )
                        payload = {
                            "action_requests": [action],
                            "review_configs": [
                                {
                                    "action_name": name,
                                    "allowed_decisions": ["approve", "reject"],
                                    "skill_call_id": call_id,
                                    "skill_plan": state["skill_plans"][call_id],
                                }
                            ],
                        }
                        [row] = await approval.record_pending(
                            db,
                            run,
                            [approval.PendingInterrupt(call_id, payload)],
                            origin=approval.RunOrigin(agent_name="test"),
                        )
                        approvals.append(row.id)
                        if plan.plan["quote"]:
                            assert row.actions[0]["args"] == {}
                            assert row.actions[0]["cost_preview"]["action_index"] == 0
                        resumed, fence = await resume_worker(db, run, ctx)
                        await approval.claim(
                            db,
                            approval.Claim(
                                run.id, {call_id: ["approve"]}, "chat", run.user_id, resumed.id
                            ),
                        )
                        await db.commit()
                        run = resumed
                        stack.enter_context(run_fence_scope(fence))
                        recorder = await start_recorder(run)
                        tools.update(
                            {t.name: t for t in saved_documents.revision_tools(org, cid, run.id)}
                        )
                    if n == 4 and asks == 1:
                        from app.services.execution_contract.identity import ContractError

                        row.decisions = ["reject"]
                        await db.flush()
                        with pytest.raises(ContractError, match="approval_required"):
                            await skill_dispatch.check(db, fence, actor, plan, name, args, ctx)
                        row.decisions = ["approve"]
                        await db.flush()
                        assert len(service.sent) == 1
                    request = SimpleNamespace(tool_call=call, tool=tools[name], state=state)

                    async def handler(req):
                        return await req.tool.ainvoke(req.tool_call)

                    message = await skill_dispatch.invoke(
                        fence, ToolDispatch(call_id, name, digest(args), False), request, handler
                    )
                    raw = message.content
                    assert isinstance(raw, str)
                    print(raw[:270], flush=True)
                    assert not raw.startswith("Error:")
                    if n in (2, 3, 4, 5, 10, 11, 13, 14):
                        artifact = await db.scalar(
                            select(ConversationArtifact).filter_by(
                                conversation_id=cid, tool_call_id=call_id
                            )
                        )
                        assert artifact and artifact.current_version_id
                        assert artifact.metadata_json["skill_plan_digest"] == plan.plan_digest
                        assert not (ctx.output_dir / artifact.display_name).exists()
                    events = await recorder.collect_after_tool_result(
                        tool_name=name, tool_call_id=call_id
                    )
                    if n in (2, 3, 4, 5, 10, 11, 13, 14):
                        assert len(events) == 1
                        assert not await recorder.collect_after_tool_result(
                            tool_name=name, tool_call_id=call_id
                        )
                    if name == "export_saved_pdf":
                        response = {"file": args["filename"].split(".")[0] + ".pdf"}
                        assert response["file"] in raw
                    elif raw.startswith("OUTPUT_FILES:"):
                        response = {"file": raw.split(": ", 1)[1]}
                    else:
                        response = json.loads(raw.split("\n\nOUTPUT_FILES:")[0])
            messages.append(ToolMessage(content=raw, name=name, tool_call_id=call_id))
    from app.services.skill_plan_lifecycle import cancel_pending, review_directory

    assert not list(ctx.output_dir.iterdir())
    assert review_directory(actor.request_id).exists()
    await cancel_pending(db, actor.request_id)
    await db.commit()
    assert not review_directory(actor.request_id).exists()
    assert len(set(approvals)) == asks
    assert len(service.sent) == 2
    assert len(lost) == int(asks == 1)
    assert service.lookups == ([next(iter(service.sent))] if asks == 1 else [])
    assert len((await db.scalars(select(ChargeLink))).all()) == 2
    assert len((await db.scalars(select(SkillPlan).filter_by(state="completed"))).all()) == 14
    outputs = (await db.scalars(select(ConversationArtifact).filter_by(conversation_id=cid))).all()
    for item in outputs:
        assert item.current_version_id and item.sha256
        version = await db.get_one(ArtifactVersion, item.current_version_id)
        data = await read_verified_version(item, version, item.sha256)
        if item.extension == "pdf":
            await asyncio.to_thread(verify_pdf, data, item.display_name, asks)
        print("artifact", item.display_name, item.current_version_id, item.sha256)
    assert sorted(a.extension for a in outputs) == [
        "hwpx",
        "pdf",
        "pdf",
        "png",
        "png",
        "png",
        "pptx",
        "xlsx",
    ]


@pytest.mark.parametrize("sandbox", [True, False])
@pytest.mark.parametrize("combined", [False, True])
async def test_diagram_independent_engine(db, monkeypatch, tmp_path, sandbox, combined):
    from app.storage import paths
    from tests.test_skill_plan_contract import DIAGRAM

    if not os.getenv("TEST_DIAGRAM_PACKAGE") or not os.getenv("TEST_DIAGRAM_IMAGE"):
        pytest.skip("local isolated diagram engine and package required")
    for key, value in {
        "artifact_revisions": True,
        "document_editor_enabled": True,
        "document_engine_socket_dir": "",
        "document_studio_image": "",
        "document_diagram_image": os.environ["TEST_DIAGRAM_IMAGE"],
        "app_env": "dev",
        "data_root": str(tmp_path / "data"),
        "artifact_storage_dir": str(tmp_path / "objects"),
        "skill_internal_auto": True,
        "skill_policy_mode": "enforce",
        "skill_sandbox_enabled": sandbox,
    }.items():
        monkeypatch.setattr(settings, key, value)
    if combined:
        if not os.getenv("TEST_STUDIO_IMAGE") or not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"):
            pytest.skip("local studio and document engines required")
        monkeypatch.setattr(settings, "document_studio_image", os.environ["TEST_STUDIO_IMAGE"])
        monkeypatch.setattr(
            settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"]
        )
        monkeypatch.setattr(settings, "document_sheet_charts_enabled", True)
    run, _, fence = await enabled_chat(db)
    run.run_source = "CHAT"
    run.metadata_json = {"skill_policy_mode": "enforce"}
    fence = replace(fence, skill_policy_mode="enforce")
    assert run.tenant_id
    ctx = SkillToolContext(
        str(run.conversation_id),
        tmp_path / "out",
        tmp_path / "skills",
        {},
        user_id=run.user_id,
        agent_id=run.agent_id,
        tenant_id=run.tenant_id,
        goal_sandbox_run_id=str(run.id),
    )
    ctx.output_dir.mkdir()
    slug = "diagram-design"
    verdicts = {}
    await attach(db, run, ctx, None, verdicts, slug, "diagram", settings.document_diagram_image)
    if combined:
        await attach(
            db, run, ctx, None, verdicts, "xlsx-studio", "studio", settings.document_studio_image
        )
    entries = []
    for name, descriptor in ctx.descriptors.items():
        skill = await db.get_one(Skill, descriptor.id)
        skill.storage_path = "skills/" + name
        entries.append({"slug": name, "id": str(skill.id)})
    await db.commit()

    async def read(db, fence, agent, skill):
        return verdicts[skill.id]

    monkeypatch.setattr(intake, "read_inspection", read)
    monkeypatch.setattr(paths, "run_data_path_or_none", lambda path, _: tmp_path / path)
    cfg = SimpleNamespace(agent_id=run.agent_id, agent_skills=entries)
    with run_fence_scope(fence):
        mounted = await intake.checked_mounts(cfg, fence, db)
        assert len(mounted) == len(entries)
        exposed = saved_documents.reference_tools(mounted)
        assert [tool.name for tool in exposed] == (
            ["read_studio_reference", "compose_studio_draft"]
            if combined
            else ["compose_studio_draft"]
        )
        compose = exposed[-1]
        assert not saved_documents.reference_tools(entries)
        with monkeypatch.context() as m:
            m.setattr(settings, "document_diagram_image", "sha256:" + "0" * 64)
            unavailable = await intake.checked_mounts(cfg, fence, db)
            assert not saved_documents.reference_tools(
                [s for s in unavailable if s["slug"] == slug]
            )
        args = {
            "kind": "diagram",
            "title": "운영절차",
            "code": DIAGRAM.replace(
                'aria-label="접수 후 확인하고 완료">',
                'aria-labelledby="flow-title flow-desc"><title id="flow-title">운영 절차</title>'
                '<desc id="flow-desc">접수 후 확인하고 완료</desc>',
            ),
        }
        history: list[AIMessage | ToolMessage] = [
            AIMessage(
                id="compose",
                content="",
                tool_calls=[{"name": compose.name, "id": "draft", "args": args}],
            )
        ]
        with drafts.chat(ctx.thread_id, history):
            result = await compose.ainvoke(args)
        history.append(ToolMessage(json.dumps(result), name=compose.name, tool_call_id="draft"))
        tool = _create_skill_execute_tool(ctx)
        call = {
            "name": tool.name,
            "args": {
                "skill_directory": f"/runtime/{ctx.thread_id}/skills/{slug}/",
                "command": result["command"],
            },
            "id": "png",
            "type": "tool_call",
        }
        history.append(AIMessage(id="image", content="", tool_calls=[call]))
        step = PrepareSkills([tool], None, None)
        for mode, socket in [("dev", str(tmp_path / "engine")), ("prod", "")]:
            with monkeypatch.context() as m:
                m.setattr(settings, "app_env", mode)
                m.setattr(settings, "document_engine_socket_dir", socket)
                assert not saved_documents.reference_tools(mounted)
                assert (await step.evaluate({"messages": history}, preflight=True))["messages"][
                    0
                ].status == "error"
        with drafts.chat(ctx.thread_id, history):
            state = await step.evaluate({"messages": history})
            assert state["skill_plans"]

            async def handler(req):
                return await req.tool.ainvoke(req.tool_call)

            reply = await skill_dispatch.invoke(
                fence,
                ToolDispatch(call["id"], tool.name, digest(call["args"]), False),
                SimpleNamespace(tool_call=call, tool=tool, state=state),
                handler,
            )
            assert reply.content == "OUTPUT_FILES: 운영절차.png"
        file = await db.scalar(select(ConversationArtifact).filter_by(tool_call_id="png"))
        assert file and file.sha256
        version = await db.get_one(ArtifactVersion, file.current_version_id)
        data = await read_verified_version(file, version, file.sha256)
        with Image.open(io.BytesIO(data), formats=["PNG"]) as png:
            png.verify()
