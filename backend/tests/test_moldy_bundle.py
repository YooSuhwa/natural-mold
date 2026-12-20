from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.agent_runtime.personal_sandbox_document import BUNDLED_DOCUMENT_HASHES
from app.config import settings
from app.models.marketplace import MarketplaceInstallation, MarketplaceItem
from app.models.skill import AgentSkillLink, Skill
from app.skills.intake import catalog, scanner
from tests.authz.d04_support import authz as authz
from tests.skill_intake.test_workflow import run_job, safe
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_sessions import HOME, SESSIONS, request
from tests.test_moldy_sessions import configured as configured
from tests.test_template_skill_auto_install import _seed_marketplace


async def links(db):
    return (
        await db.execute(
            select(AgentSkillLink, Skill, MarketplaceInstallation)
            .join(Skill, Skill.id == AgentSkillLink.skill_id)
            .join(MarketplaceInstallation, MarketplaceInstallation.installed_skill_id == Skill.id)
        )
    ).all()


async def test_default_bundle_is_versioned_reused_and_partial(
    db, client, configured, tmp_path, monkeypatch
):
    await _seed_marketplace(db, tmp_path, monkeypatch)
    item = (await db.scalars(select(MarketplaceItem).filter_by(slug="xlsx-spreadsheet"))).one()
    item.status = "draft"
    await db.commit()
    monkeypatch.setattr(scanner, "scan", safe)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "d" * 64)
    while await catalog.inspect_next(db):
        pass

    async def statuses():
        home = await client.get(HOME)
        assert home.status_code == 200, home.text
        return {row["format"]: row["state"] for row in home.json()["document_skills"]}

    assert (
        await client.post(SESSIONS, json={**request(), "intent": "prepare_documents"})
    ).status_code == 422
    assert await statuses() == {}
    body = request()
    first = await client.post(SESSIONS, json=body)
    assert first.status_code == 200, first.text
    aid = UUID(first.json()["agent_id"])
    assert not await links(db)
    assert await statuses() == {"docx": "inspecting", "pptx": "inspecting", "xlsx": "unavailable"}
    await run_job()
    await run_job()
    assert await statuses() == {"docx": "sandbox", "pptx": "sandbox", "xlsx": "unavailable"}
    second = await client.post(
        SESSIONS, json={**request(), "expected_generation": first.json()["main_generation"]}
    )
    assert second.status_code == 200, second.text
    assert not await links(db)
    assert not (await db.scalars(select(MarketplaceInstallation))).all()
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    restored = await client.post(
        SESSIONS, json={**request(), "expected_generation": first.json()["main_generation"]}
    )
    assert restored.status_code == 200, restored.text
    attached = await links(db)
    assert {s.slug for _, s, _ in attached} == {"docx-document", "pptx-presentation"}
    for link, skill, install in attached:
        assert link.agent_id == aid
        assert (
            link.config["moldy_default"]["sha256"]
            == skill.content_hash
            == BUNDLED_DOCUMENT_HASHES[skill.slug]
        )
        assert link.config["moldy_default"]["version_id"] == str(install.version_id)
    lookup = await client.post(
        "/api/moldy/candidates/search",
        json={"trigger": "@", "kinds": ["skill"], "query": "docx", "intent_hint": "view"},
    )
    assert lookup.status_code == 200, lookup.text
    found = lookup.json()["items"]
    assert len(found) == 1 and found[0]["label"] == "docx-document"
    assert "storage_path" not in lookup.text and "moldy_default" not in lookup.text
    item.status = "published"
    await db.commit()
    assert await catalog.inspect_next(db)
    await client.post(
        SESSIONS, json={**request(), "expected_generation": first.json()["main_generation"]}
    )
    await run_job()
    again = {
        **request(),
        "intent": "prepare_documents",
        "expected_generation": first.json()["main_generation"],
    }
    for _ in range(2):
        result = await client.post(SESSIONS, json=again)
        assert result.status_code == 200, result.text
    assert await statuses() == {"docx": "linked", "pptx": "linked", "xlsx": "linked"}
    assert len(await links(db)) == 3
    assert len((await db.scalars(select(MarketplaceInstallation))).all()) == 3

    from app.authz.moldy_documents import approved_links
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID

    ctx = unit_context(TEST_USER_ID)
    all_links = [row[0] for row in await links(db)]
    assert len(await approved_links(db, ctx, all_links)) == 3
    from app.authz.moldy_documents import documents_allowed
    from app.skills.runtime_dict import to_runtime_dict

    docs = [
        {**to_runtime_dict(skill), "_inspection": "verified"} for _, skill, _ in await links(db)
    ]
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    assert not await documents_allowed(db, ctx, aid, docs)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    assert await documents_allowed(db, ctx, aid, docs)
    for field, value in [
        ("installed_sha256", "0" * 64),
        ("source_version_id", "old"),
        ("source_item_id", "other"),
        ("_inspection", None),
        ("_execution_adapter", "image"),
        ("is_dirty", True),
    ]:
        assert not await documents_allowed(db, ctx, aid, [{**docs[0], field: value}])
    first_link, original, installation = attached[0]
    installation.install_status = "disabled"
    await db.commit()
    assert len(await approved_links(db, ctx, all_links)) == 2
    assert not await documents_allowed(db, ctx, aid, docs)
    assert (
        await client.post(
            SESSIONS, json={**request(), "expected_generation": first.json()["main_generation"]}
        )
    ).status_code == 200
    await db.refresh(installation)
    assert installation.install_status == "disabled"
    installation.install_status = "active"
    original.is_dirty = True
    original.description = "내가 고친 설명"
    await db.commit()
    assert not await approved_links(db, ctx, [first_link])
    assert (
        await client.post(
            SESSIONS, json={**request(), "expected_generation": first.json()["main_generation"]}
        )
    ).status_code == 200
    await db.refresh(original)
    assert original.is_dirty and original.description == "내가 고친 설명"
    assert len(await links(db)) == 3


def test_stored_policy_keeps_only_the_bound_document_tool(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock, MagicMock
    from uuid import uuid4

    from app.agent_runtime import runtime_agent_builder as builder
    from app.agent_runtime.runtime_policy import resolve_runtime_policy
    from app.agent_runtime.skill_evidence_guard import SkillEvidenceGuard
    from app.agent_runtime.skill_executor import _create_skill_execute_tool
    from app.chat_recovery.fence import RunFence, run_fence_scope
    from app.marketplace.skill_runtime import SkillToolContext
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID

    ctx = unit_context(TEST_USER_ID)
    fence = RunFence(
        uuid4(),
        "moldy-eg-e-docs",
        1,
        uuid4(),
        ctx,
        uuid4(),
        contract_version=1,
        skill_policy_mode="enforce",
    )
    context = SkillToolContext(
        thread_id=str(fence.conversation_id),
        tenant_id=ctx.tenant_id,
        output_dir=tmp_path / "out",
        runtime_root=tmp_path,
        run_id=str(fence.run_id),
        goal_sandbox_run_id=str(fence.run_id),
    )
    executor = _create_skill_execute_tool(context)
    other = _create_skill_execute_tool(context)
    guard = SkillEvidenceGuard(AsyncMock())
    policy = resolve_runtime_policy({"version": 1})
    monkeypatch.setattr(builder, "_build_agent_impl", lambda **options: options["tools"])

    def selected():
        return builder.build_agent(
            MagicMock(), [executor, other], "docs", runtime_policy=policy, middleware=[guard]
        )

    with run_fence_scope(fence):
        assert not selected()
        guard.executor = executor
        guard.owner = fence
        assert len(selected()) == 1 and selected()[0] is executor
    assert not selected()


async def test_default_documents_and_chat_without_agent_creation(
    db, client, configured, tmp_path, monkeypatch, detached_reader
):
    from app.models.agent import Agent
    from app.models.conversation_run_input import ConversationRunInput
    from app.services.moldy_selections import selected
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID, make_agent
    from tests.test_ag_ui_command_http import _body, _endpoint, _remote_predecessor
    from tests.test_registration import GRANTED, _refused, _set

    other = await make_agent(db, name="몰디", model_id=configured, system_prompt="내가 만든 도우미")
    original = other.id
    await _seed_marketplace(db, tmp_path, monkeypatch)
    await _set(db, {"agent": GRANTED})
    ordinary = {"name": "몰디", "model_id": str(configured), "system_prompt": "직접 생성"}
    _refused(await client.post("/api/agents", json=ordinary), "cap_create_agent")
    monkeypatch.setattr(scanner, "scan", safe)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "d" * 64)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    while await catalog.inspect_next(db):
        pass
    first = await client.post(SESSIONS, json=request())
    assert first.status_code == 200, first.text
    session = first.json()
    managed = UUID(session["agent_id"])
    assert managed != original
    for _ in range(3):
        await run_job()
    again = await client.post(
        SESSIONS,
        json={
            **request(),
            "intent": "prepare_documents",
            "expected_generation": session["main_generation"],
        },
    )
    assert again.status_code == 200 and again.json()["agent_id"] == str(managed)
    records = await links(db)
    assert len(records) == 3
    assert {
        skill.slug: skill.content_hash for link, skill, _ in records if link.agent_id == managed
    } == BUNDLED_DOCUMENT_HASHES
    assert (await client.get(HOME)).json()["builder_instruction_ref"] is None
    cid = UUID(session["conversation_id"])
    await _remote_predecessor(db, cid)
    message = _body(cid)
    lookup = await client.post(
        "/api/moldy/candidates/search", json={"trigger": "/", "kinds": ["skill"], "query": "docx"}
    )
    assert lookup.status_code == 200, lookup.text
    (choice,) = lookup.json()["items"]
    assert choice["id"] == str(
        next(skill.id for _, skill, _ in records if skill.slug == "docx-document")
    )
    message["messages"][0]["content"] = "/docx-document 보고서"
    message["forwardedProps"] = {
        "moldy": {
            "main": {
                key: session[key]
                for key in (
                    "main_conversation_id",
                    "main_generation",
                    "context_revision",
                    "checkpoint_id",
                )
            },
            "composerRefs": {
                "version": 1,
                "bindings": [
                    {
                        "key": "s",
                        "kind": "skill",
                        "id": choice["id"],
                        "revision": choice["revision"],
                    }
                ],
                "segments": [{"ref": "s", "display": "/docx-document"}, {"text": " 보고서"}],
            },
        }
    }
    admitted = await client.post(_endpoint(cid), json=message)
    assert admitted.status_code == 200, admitted.text
    row = (
        await db.scalars(
            select(ConversationRunInput).where(ConversationRunInput.conversation_id == cid)
        )
    ).one()
    assert row.agent_id == managed and row.status == "pending"
    refs = await selected(db, unit_context(TEST_USER_ID), cid, row.id)
    assert [str(ref["id"]) for ref in refs] == [choice["id"]]
    _refused(await client.post("/api/agents", json=ordinary), "cap_create_agent")
    rows = (await db.scalars(select(Agent).execution_options(populate_existing=True))).all()
    assert {(a.id, a.name, a.is_moldy_managed) for a in rows} == {
        (original, "몰디", False),
        (managed, "몰디", True),
    }
    assert next(a for a in rows if a.id == original).system_prompt == "내가 만든 도우미"


async def test_managed_office_install_without_personal_creation_caps(
    db, client, configured, tmp_path, monkeypatch, authz
):
    from app.authz.skill_access import require_create_skill
    from app.exceptions import AppError
    from app.models.skill_intake import SkillIntake
    from app.models.skill_revision import SkillRevision
    from app.skills.intake import sources
    from tests.authz.d04_support import allow
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID, override_get_current_user
    from tests.test_registration import GRANTED, _set

    await _set(db, {"agent": GRANTED})
    ctx = unit_context(TEST_USER_ID)
    actor = await override_get_current_user()
    session = (await client.post(SESSIONS, json=request())).json()
    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(scanner, "scan", safe)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "d" * 64)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    while await catalog.inspect_next(db):
        pass
    items = (
        await db.scalars(
            select(MarketplaceItem).where(MarketplaceItem.slug.in_(BUNDLED_DOCUMENT_HASHES))
        )
    ).all()
    assert len(items) == 3
    permissions = allow(
        ("can_use", f"llm_model:{configured}"), ("can_run", "agent:" + session["agent_id"])
    )

    async def states():
        response = await client.get(HOME)
        assert response.status_code == 200, response.text
        return {r["state"] for r in response.json()["document_skills"]}

    async def prepare():
        response = await client.post(
            SESSIONS,
            json={
                **request(),
                "expected_generation": session["main_generation"],
                "intent": "prepare_documents",
            },
        )
        assert response.status_code == 200, response.text

    authz.use(permissions)
    await prepare()
    assert not await db.scalar(select(SkillIntake.id))
    denied = await states()
    auth = authz.use(
        permissions
        | allow(
            *[
                (perm, f"marketplace_item:{item.id}")
                for item in items
                for perm in ("can_view", "can_install")
            ]
        )
    )

    with pytest.raises(AppError) as error:
        await require_create_skill(auth, ctx)
    assert error.value.status == 403
    with pytest.raises(AppError) as wrong:
        await sources.market(
            db,
            ctx,
            actor,
            auth,
            sources.Market(item_id=items[0].id, version_id=items[0].latest_version_id),
            managed_agent_id=uuid4(),
        )
    assert wrong.value.status == 404
    await db.commit()
    await _set(db, {"agent": GRANTED, "skill": GRANTED})
    await prepare()
    assert await states() == {"restricted"}
    assert not await db.scalar(select(SkillIntake.id))
    await _set(db, {"agent": GRANTED})
    await prepare()
    assert await states() == {"inspecting"}
    assert denied == {"restricted"}
    for _ in items:
        await run_job()
    authz.use(permissions)
    await prepare()
    assert not await links(db) and await states() == {"restricted"}
    auth = authz.use(
        permissions
        | allow(
            *[
                (perm, f"marketplace_item:{item.id}")
                for item in items
                for perm in ("can_view", "can_install")
            ]
        )
    )
    await prepare()
    await prepare()
    assert await states() == {"linked"}
    installed = await links(db)
    assert len(installed) == 3
    for link, skill, installation in installed:
        assert str(link.agent_id) == session["agent_id"]
        assert link.config["moldy_default"]["sha256"] == BUNDLED_DOCUMENT_HASHES[skill.slug]
        intake = (
            await db.scalars(
                select(SkillIntake).filter_by(state="committed", content_hash=skill.content_hash)
            )
        ).one()

        assert intake.result["skill_id"] == str(skill.id)
        revision = await db.get_one(SkillRevision, skill.current_revision_id)
        assert revision.metadata_json["moldy_assignment"] == {
            "agent_id": session["agent_id"],
            "org_id": str(ctx.org_id),
            "item_id": str(installation.item_id),
            "version_id": str(installation.version_id),
            "source": "system_seed",
            "sha256": skill.content_hash,
        }
    with pytest.raises(AppError) as error:
        await sources.market(
            db,
            ctx,
            actor,
            auth,
            sources.Market(item_id=items[0].id, version_id=items[0].latest_version_id),
        )
    assert error.value.status == 403
    with pytest.raises(AppError) as error:
        await require_create_skill(auth, ctx)
    assert error.value.status == 403


@pytest.mark.parametrize("copy_before", [False, True])
async def test_preparation_after_approved_version_change_and_return(
    db, client, configured, tmp_path, monkeypatch, copy_before
):
    from app.authz.moldy_documents import documents_allowed
    from app.models.marketplace import MarketplaceVersion
    from app.skills.runtime_dict import to_runtime_dict
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_ad_installation import commit, receive

    ctx = unit_context(TEST_USER_ID)
    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(scanner, "scan", safe)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "d" * 64)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    while await catalog.inspect_next(db):
        pass
    start = await client.post(SESSIONS, json=request())
    assert start.status_code == 200, start.text
    aid = UUID(start.json()["agent_id"])
    generation = start.json()["main_generation"]
    for _ in range(3):
        await run_job()

    async def prepare(intent="prepare_documents"):
        data = {**request(), "expected_generation": generation, "intent": intent}
        result = await client.post(SESSIONS, json=data)
        assert result.status_code == 200, result.text
        replay = await client.post(SESSIONS, json=data)
        assert replay.json() == result.json()

    async def states():
        result = await client.get(HOME)
        assert result.status_code == 200, result.text
        return {row["format"]: row["state"] for row in result.json()["document_skills"]}

    await prepare()
    ready = {"docx": "linked", "pptx": "linked", "xlsx": "linked"}
    assert await states() == ready
    link, skill, installation = next(
        row for row in await links(db) if row[1].slug == "docx-document"
    )
    initial = link.config
    first = await db.get_one(MarketplaceVersion, installation.version_id)
    item = await db.get_one(MarketplaceItem, first.item_id)
    second = MarketplaceVersion(
        item_id=item.id,
        resource_type="skill",
        version_number=first.version_number + 1,
        version_label="2",
        payload_kind=first.payload_kind,
        storage_path=first.storage_path,
        payload=first.payload,
        content_hash=first.content_hash,
        size_bytes=first.size_bytes,
        execution_profile=first.execution_profile,
        source_commit="c" * 40,
    )
    db.add(second)
    await db.flush()
    item.latest_version_id = second.id
    await db.commit()
    await prepare()
    await db.refresh(link)
    assert link.config == initial
    assert await catalog.inspect_next(db)
    await prepare()
    await db.refresh(installation)
    await db.refresh(link)
    assert link.config == initial and installation.version_id == first.id

    async def create_personal():
        copy = await commit(client, await receive(client, item, second, None, "new_copy"))
        personal = await db.get_one(Skill, UUID(copy["skill_id"]))
        assert personal.id != skill.id
        personal.is_dirty = True
        personal.description = "직접 편집한 별도 사본"
        await db.commit()
        return personal

    personal = None
    for target in (second, first):
        if target == first and copy_before:
            personal = await create_personal()
        previous = link.config
        saved = {**to_runtime_dict(skill), "_inspection": "verified"}
        assert await documents_allowed(db, ctx, aid, [saved])
        result = await commit(
            client,
            await receive(client, item, target, None, "overwrite_existing", str(installation.id)),
        )
        assert result["skill_id"] == str(skill.id)
        await db.refresh(skill)
        await db.refresh(installation)
        assert installation.version_id == target.id == skill.source_marketplace_version_id
        await prepare("send")
        await db.refresh(link)
        assert link.config == previous
        assert not await documents_allowed(db, ctx, aid, [saved])
        assert (await states())["docx"] == "pending"
        approved_revision = skill.current_revision_id
        if target == second:
            from app.approvals import inbox, service
            from app.models.skill_intake import SkillCatalogVerdict
            from app.services.conversation_run_state import transition_run
            from tests.test_ag_ui_command_http import _remote_predecessor
            from tests.test_approval_requests import _payload, _record
            from tests.test_registration import GRANTED, _set

            async def unchanged(expected=previous):
                await prepare()
                await db.refresh(link)
                assert link.config == expected

            run = await _remote_predecessor(db, UUID(start.json()["conversation_id"]))
            await unchanged()
            await transition_run(db, run, "interrupted", interrupt_id="review-doc")
            (pending,) = await _record(db, run, service.PendingInterrupt("review-doc", _payload()))
            prior_actions = pending.actions
            await unchanged()
            await db.refresh(pending)
            assert pending.status == "pending" and pending.actions == prior_actions
            await inbox.close(db, pending, "run_closed")
            await db.commit()
            catalog_row = (
                await db.scalars(select(SkillCatalogVerdict).filter_by(version_id=target.id))
            ).one()
            from app.models.agent import Agent
            from app.models.organization import Organization
            from app.storage.paths import run_data_path_or_none

            current = await db.get_one(Agent, aid)
            root = run_data_path_or_none(skill.storage_path, ctx.tenant_id)
            assert root and root.resolve().is_relative_to(tmp_path.resolve())
            added = root / "modified-in-place.txt"
            with added.open("x") as changed:
                changed.write("personal edit")
            await unchanged()
            assert added.read_text() == "personal edit"
            added.unlink()
            org = await db.get_one(Organization, ctx.org_id)
            restricted = {
                **(org.settings or {}),
                "catalog_policy": {
                    "items": [{"type": "skill", "id": str(item.id), "enabled": False}]
                },
            }
            for obj, attr, bad in [
                (org, "settings", restricted),
                (current, "runtime_policy", {"version": 1, "tools": []}),
                (skill, "is_dirty", True),
                (skill, "content_hash", "0" * 64),
                (installation, "is_dirty", True),
                (installation, "install_status", "disabled"),
                (link, "link_status", "broken"),
                (catalog_row, "status", "held"),
                (skill, "origin_marketplace_version_id", first.id),
            ]:
                good = getattr(obj, attr)
                setattr(obj, attr, bad)
                await db.commit()
                await unchanged()
                await db.refresh(obj)
                assert getattr(obj, attr) == bad
                setattr(obj, attr, good)
                await db.commit()
            monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
            await unchanged()
            monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
            await _set(db, {"skill": GRANTED})
            await unchanged()
            await _set(db, {})
        elif not copy_before:
            personal = await create_personal()
        await prepare()
        await db.refresh(link)
        assert link.config["moldy_default"]["version_id"] == str(target.id)
        await prepare()
        assert await states() == ready
        assert len(await links(db)) == 3
        await db.refresh(skill)
        assert skill.current_revision_id == approved_revision
        assert len((await db.scalars(select(MarketplaceInstallation))).all()) == (
            3 if target == second else 4
        )
        if target == first:
            from app.marketplace.origin_service import (
                bulk_derive_installation_summaries,
                derive_installation_summary,
            )

            detail = await derive_installation_summary(db, item=item, context=ctx)
            cards = await bulk_derive_installation_summaries(db, items=[item], context=ctx)
            for summary in (detail, cards[item.id]):
                assert summary.installation_id == installation.id
                assert summary.installed_resource_id == skill.id
                assert not summary.dirty
                assert summary.update_available
            assert personal is not None
            await db.refresh(personal)
            assert personal.is_dirty and personal.description == "직접 편집한 별도 사본"
            assert not await db.get(AgentSkillLink, (aid, personal.id))
        assert not await documents_allowed(db, ctx, aid, [saved])
        assert await documents_allowed(
            db, ctx, aid, [{**to_runtime_dict(skill), "_inspection": "verified"}]
        )
    assert link.config == initial
