"""A skill that uses keys opens someone else's change only after its owner confirms it."""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import Response
from sqlalchemy import delete, select

from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.credentials.creation import CredentialCreation
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.audit_event import AuditEvent
from app.models.authz import ResourceGrant
from app.models.marketplace import SkillCredentialBinding
from app.models.model import Model
from app.models.organization import OrganizationMember
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_builder_session import JsonValue, SkillBuilderSession
from app.models.skill_revision import SkillRevision
from app.schemas.skill_builder import SkillBuilderMode
from app.services import skill_builder_service
from app.services.skill_builder_mutation_scope import SkillBuilderMutationTarget
from app.services.user_service import delete_user
from app.skills.change_scope import AllowedSkill, load_for_change
from app.skills.intake.evidence import verify
from app.skills.intake.owner_check import waiting_changes
from tests.authz.agent_route_fixture import DownAuthz
from tests.authz.d04_support import OTHER_ORG_ID
from tests.authz.shared_skill_support import (
    EDITOR,
    KEYS,
    OWNER,
    ROOT,
    SAVES,
    Shared,
    run_job,
    save,
    shared,
    stored,
    version,
)
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    create_test_credential,
    unit_context,
)
from tests.conftest import TestSession
from tests.test_marketplace_install import _make_published_skill_item

__all__ = ["shared"]

inspected = pytest.mark.parametrize("shared", [True], indirect=True, ids=["inspected"])
unchecked = pytest.mark.parametrize("shared", [False], indirect=True, ids=["unchecked"])
KEYED_SAVES = [name for name in SAVES if name != "body"]
DECLARATION = "agents/moldy.yaml"


async def opens(skill_id: str) -> bool:
    """Whether the skill's current version may run for its owner, with the owner's keys."""
    async with TestSession() as db:
        skill = await db.get_one(Skill, UUID(skill_id))
        try:
            await verify(db, unit_context(skill.user_id), skill, required=True)
        except AppError as error:
            assert error.code == "skill_held"
            return False
        return True


async def card(shared: Shared, skill_id: str, owner: UUID = OWNER) -> dict:
    """The owner's inspection card of the current version."""
    shared.act_as(owner)
    state = (await shared.client.get(f"/api/skills/{skill_id}/inspection")).json()
    return (await shared.client.get(f"{ROOT}/{state['intake_id']}")).json()


async def confirm(shared: Shared, skill_id: str, view: dict) -> int:
    answer = await shared.client.post(
        f"/api/skills/{skill_id}/inspection/confirm",
        headers={"Idempotency-Key": uuid4().hex},
        json={
            "report_digest": view["report_digest"],
            "decision_digest": view["decision_digest"],
            "confirmed": True,
        },
    )
    return answer.status_code


async def put(shared: Shared, skill_id: str, path: str, content: str) -> int:
    url = f"/api/skills/{skill_id}/files/{path}"
    return (await shared.client.put(url, json={"content": content})).status_code


@inspected
@pytest.mark.parametrize("name", KEYED_SAVES)
async def test_only_the_owner_opens_an_editors_change(shared: Shared, name: str) -> None:
    skill_id = await shared.create("keyed", "manager")
    assert await opens(skill_id)
    saved = await save(shared, skill_id, name, await version(skill_id))
    assert saved.status_code in (200, 201), saved.text
    await run_job()
    assert not await opens(skill_id)
    view = await card(shared, skill_id)
    assert (view["decision"], view["decision_reasons"]) == ("confirm", ["owner_check"])
    [change] = view["owner_check"]["changes"]
    assert (change["revision_id"], bool(change["changed_by"])) == (
        str((await stored(skill_id)).current_revision_id),
        True,
    )
    shared.act_as(EDITOR)
    assert await confirm(shared, skill_id, view) == 409
    assert (await shared.client.post(f"{ROOT}/{view['id']}/commit", json={})).status_code in (
        404,
        422,
    )
    assert not await opens(skill_id)
    shared.act_as(OWNER)
    assert await confirm(shared, skill_id, view) == 200
    assert await opens(skill_id)


@inspected
async def test_a_confirmation_holds_for_those_files_only(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    first = (await stored(skill_id)).current_revision_id
    for content in ("둘", "셋"):
        shared.act_as(EDITOR)
        assert await put(shared, skill_id, "notes.md", content) == 200
        await run_job()
        assert not await opens(skill_id)
        view = await card(shared, skill_id)
        assert [change["files"] for change in view["owner_check"]["changes"]] == [["notes.md"]]
        assert await confirm(shared, skill_id, view) == 200
        assert await opens(skill_id)
    async with TestSession() as db:
        skill = await db.get_one(Skill, UUID(skill_id))
        files = {name: view[name] for name in ("content_hash", "profile_digest")}
        assert await waiting_changes(db, skill, **files) == []
        for name in files:
            assert await waiting_changes(db, skill, **{**files, name: "0" * 64})
    again = await shared.client.post(
        f"/api/skills/{skill_id}/inspection/rescan", headers={"Idempotency-Key": "again"}
    )
    assert again.status_code == 202, again.text
    await run_job()
    assert await opens(skill_id), "the owner already confirmed these files"
    shared.act_as(EDITOR)
    url = f"/api/skills/{skill_id}/revisions/{first}/rollback"
    assert (await shared.client.post(url)).status_code == 200
    await run_job()
    assert not await opens(skill_id)


@inspected
async def test_the_owners_save_does_not_open_a_change_they_never_confirmed(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    first = (await stored(skill_id)).current_revision_id
    assert await put(shared, skill_id, "notes.md", "둘") == 200
    await run_job()
    changed = (await stored(skill_id)).current_revision_id
    shared.act_as(OWNER)
    assert (await save(shared, skill_id, "add", {})).status_code == 201
    await run_job()
    assert not await opens(skill_id)
    view = await card(shared, skill_id)
    assert [c["revision_id"] for c in view["owner_check"]["changes"]] == [str(changed)]
    url = f"/api/skills/{skill_id}/revisions/{first}/rollback"
    assert (await shared.client.post(url)).status_code == 200
    await run_job()
    assert await opens(skill_id), "the owner's own files need no confirmation"


@inspected
async def test_a_key_declared_before_or_after_the_change_counts(shared: Shared) -> None:
    skill_id = await shared.create("package", "editor")
    assert await put(shared, skill_id, "notes.md", "둘") == 200
    await run_job()
    assert await opens(skill_id), "no key is involved"
    for change in ("add", "remove"):
        shared.act_as(EDITOR)
        if change == "add":
            assert await put(shared, skill_id, DECLARATION, KEYS) == 200
        else:
            url = f"/api/skills/{skill_id}/files/{DECLARATION}"
            assert (await shared.client.delete(url)).status_code == 200
        await run_job()
        assert not await opens(skill_id), change
        view = await card(shared, skill_id)
        assert await confirm(shared, skill_id, view) == 200


async def connect(skill_id: str) -> None:
    """An agent still holds a key it connected to this skill."""
    async with TestSession() as db:
        model = Model(provider="openai", model_name="m", display_name="M")
        db.add(model)
        await db.flush()
        agent = Agent(
            user_id=OWNER,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            name="A",
            system_prompt="p",
            model_id=model.id,
        )
        db.add(agent)
        await db.flush()
        config = {"credential_bindings": {"api": str(uuid4())}}
        db.add(AgentSkillLink(agent_id=agent.id, skill_id=UUID(skill_id), config=config))
        await db.commit()


async def bind(skill_id: str) -> None:
    """The owner's key is still bound to this skill."""
    async with TestSession() as db:
        key = CredentialCreation(definition_key="http_bearer", name="k", data={"token": "t"})
        credential = await create_test_credential(db, key, unit_context(OWNER))
        db.add(
            SkillCredentialBinding(
                skill_id=UUID(skill_id),
                user_id=OWNER,
                requirement_key="api",
                credential_id=credential.id,
            )
        )
        await db.commit()


@pytest.mark.parametrize("held", [connect, bind])
async def test_a_key_that_is_still_connected_counts(
    shared: Shared, held: Callable[[str], Awaitable[None]]
) -> None:
    skill_id = await shared.create("package", "editor")
    await held(skill_id)
    saved = await put(shared, skill_id, "notes.md", "둘")
    if not shared.inspected:
        assert saved == 403
        return
    assert saved == 200
    await run_job()
    assert not await opens(skill_id)


@inspected
async def test_a_version_nobody_recorded_an_author_check_for_waits(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    assert await put(shared, skill_id, "notes.md", "둘") == 200
    async with TestSession() as db:
        rows = await db.scalars(select(SkillRevision).filter_by(skill_id=UUID(skill_id)))
        for row in rows:
            kept = {"execution_tree_hash": (row.metadata_json or {})["execution_tree_hash"]}
            row.metadata_json = kept
        await db.commit()
    await run_job()
    shared.act_as(OWNER)
    url = f"/api/skills/{skill_id}/inspection/rescan"
    assert (await shared.client.post(url, headers={"Idempotency-Key": "r"})).status_code == 202
    await run_job()
    assert not await opens(skill_id)


@inspected
async def test_a_new_owner_confirms_a_change_that_still_waits(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    assert await put(shared, skill_id, "notes.md", "둘") == 200
    await run_job()
    shared.act_as(OWNER)
    moved = await shared.client.post(
        f"/api/resources/skill/{skill_id}/transfer", json={"new_owner_id": str(EDITOR)}
    )
    assert moved.status_code == 200, moved.text
    shared.allow(EDITOR, "owner", skill_id)
    shared.act_as(EDITOR)
    url = f"/api/skills/{skill_id}/inspection/rescan"
    assert (await shared.client.post(url, headers={"Idempotency-Key": "n"})).status_code == 202
    await run_job()
    assert not await opens(skill_id)
    view = await card(shared, skill_id, EDITOR)
    assert await confirm(shared, skill_id, view) == 200
    assert await opens(skill_id)


@unchecked
@pytest.mark.parametrize("name", [*KEYED_SAVES, "restore", "new key"])
async def test_without_inspection_only_the_owner_changes_what_runs(
    shared: Shared, name: str
) -> None:
    skill_id = await shared.create("package" if name == "new key" else "keyed", "manager")
    before = await stored(skill_id)
    if name == "restore":
        url = f"/api/skills/{skill_id}/revisions/{before.current_revision_id}/rollback"
        saved = await shared.client.post(url)
    elif name == "new key":
        url = f"/api/skills/{skill_id}/files/{DECLARATION}"
        saved = await shared.client.put(url, json={"content": KEYS})
    else:
        saved = await save(shared, skill_id, name, await version(skill_id))
    after = await stored(skill_id)
    if name == "name":
        assert saved.status_code == 200, saved.text
        return
    assert (saved.status_code, saved.json()["error"]["code"]) == (403, "skill_owner_required")
    assert (after.current_revision_id, after.storage_path, after.credential_requirements) == (
        before.current_revision_id,
        before.storage_path,
        before.credential_requirements,
    )
    shared.act_as(OWNER)
    assert (await shared.client.get(f"/api/skills/{skill_id}/files/notes.md")).text == "하나"
    if name != "restore":
        assert await put(shared, skill_id, "notes.md", "둘") == 200


ASK = {"mode": "always"}
NEVER = {"mode": "never"}
SOMETIMES = {
    "mode": "when",
    "rule": {"all": [{"source": "args", "path": "/x", "op": "eq", "value": "1"}]},
}


@pytest.mark.parametrize(
    ("kind", "before", "after", "code"),
    [
        ("keyed", None, NEVER, 403),
        ("keyed", ASK, NEVER, 403),
        ("keyed", ASK, None, 403),
        ("keyed", None, ASK, 200),
        ("keyed", NEVER, ASK, 200),
        ("keyed", NEVER, None, 200),
        ("keyed", NEVER, SOMETIMES, 200),
        ("keyed", None, SOMETIMES, 403),
        ("package", None, NEVER, 200),
    ],
)
async def test_an_editor_never_makes_a_skill_with_keys_ask_less(
    shared: Shared, kind: str, before: dict | None, after: dict | None, code: int
) -> None:
    skill_id = await shared.create(kind, "manager")
    url = f"/api/skills/{skill_id}/approval-default"
    shared.act_as(OWNER)
    assert (await shared.client.put(url, json={"default": before})).status_code == 200
    shared.act_as(EDITOR)
    answer = await shared.client.put(url, json={"default": after})
    assert answer.status_code == code, answer.text
    assert (await stored(skill_id)).approval_default == (after if code == 200 else before)


@inspected
async def test_the_owner_finds_who_changed_the_skill_in_their_activity(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    assert await put(shared, skill_id, "notes.md", "둘") == 200
    revision = str((await stored(skill_id)).current_revision_id)
    shared.act_as(OWNER)
    events = (await shared.client.get("/api/audit-events", params={"scope": "mine"})).json()
    seen = {(row["action"], row["target_id"]): row["actor_user_id"] for row in events["items"]}
    assert seen[("skill.file_update", skill_id)] == str(EDITOR)
    assert seen[("skill_revision.create", revision)] == str(EDITOR)
    async with TestSession() as db:
        held = await db.scalars(
            select(AuditEvent.actor_user_id).where(AuditEvent.action == "skill.held")
        )
        assert EDITOR in set(held)


@inspected
async def test_a_deleted_accounts_change_stays_and_still_waits(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    assert await put(shared, skill_id, "notes.md", "둘") == 200
    await run_job()
    async with TestSession() as db:
        await delete_user(db, EDITOR)
        await db.commit()
    skill = await stored(skill_id)
    async with TestSession() as db:
        revision = await db.get(SkillRevision, skill.current_revision_id)
        assert revision is not None
    view = await card(shared, skill_id)
    assert view["decision"] == "confirm"
    assert [change["changed_by"] for change in view["owner_check"]["changes"]] == [None]
    assert await confirm(shared, skill_id, view) == 200


async def commit(shared: Shared, receipt: Response, *, confirmed: bool) -> int:
    """The owner's answer to a draft or a marketplace version that replaces the skill."""
    view = (await shared.client.get(f"{ROOT}/{receipt.json()['id']}")).json()
    answer = await shared.client.post(
        f"{ROOT}/{view['id']}/commit",
        headers={"Idempotency-Key": uuid4().hex},
        json={
            "report_digest": view["report_digest"],
            "decision_digest": view["decision_digest"],
            "confirmed": confirmed,
        },
    )
    return answer.status_code


async def rescan(shared: Shared, skill_id: str) -> None:
    answer = await shared.client.post(
        f"/api/skills/{skill_id}/inspection/rescan", headers={"Idempotency-Key": uuid4().hex}
    )
    assert answer.status_code == 202, answer.text
    await run_job()


async def improve(shared: Shared, session_id: UUID) -> Response:
    """The owner submits the draft made from the skill as it was when the session began."""
    async with TestSession() as db:
        session = await db.get_one(SkillBuilderSession, session_id)
        base = session.base_snapshot
        assert base is not None
        files = base["files"]
        assert isinstance(files, list)
        kept = ("name", "slug", "credential_requirements", "execution_profile")
        added: dict[str, JsonValue] = {"path": "owner.md", "content": "소유자", "role": "reference"}
        draft: dict[str, JsonValue] = {name: base[name] for name in kept}
        draft |= {"description": base["description"] or "메모", "files": [*files, added]}
        await skill_builder_service.save_draft_package(
            db, SkillBuilderMutationTarget(session_id, unit_context(OWNER)), draft
        )
        await db.commit()
        await db.refresh(session)
        opened = session.updated_at.isoformat()
    shared.act_as(OWNER)
    receipt = await shared.client.post(
        f"{ROOT}/builder",
        headers={"Idempotency-Key": uuid4().hex},
        json={"session_id": str(session_id), "version": opened},
    )
    assert receipt.status_code == 202, receipt.text
    await run_job()
    return receipt


async def begin(skill_id: str) -> UUID:
    async with TestSession() as db:
        session = await skill_builder_service.create_session(
            db,
            context=unit_context(OWNER),
            user_request="다듬어 줘",
            mode=SkillBuilderMode.IMPROVE,
            source_skill_id=UUID(skill_id),
        )
        await db.commit()
        return session.id


@inspected
@pytest.mark.parametrize("name", ["file", "tools"])
async def test_an_improvement_asks_about_the_change_it_builds_on(shared: Shared, name: str) -> None:
    skill_id = await shared.create("keyed", "editor")
    session = await begin(skill_id) if name == "tools" else None
    shared.act_as(EDITOR)
    assert (await save(shared, skill_id, name, await version(skill_id))).status_code == 200
    changed = str((await stored(skill_id)).current_revision_id)
    await run_job()
    receipt = await improve(shared, session or await begin(skill_id))
    view = (await shared.client.get(f"{ROOT}/{receipt.json()['id']}")).json()
    assert (view["decision"], view["decision_reasons"]) == ("confirm", ["owner_check"])
    assert view["owner_check"]["skill_id"] == skill_id
    assert [change["revision_id"] for change in view["owner_check"]["changes"]] == [changed]
    assert await commit(shared, receipt, confirmed=False) == 409
    assert not await opens(skill_id)
    assert await commit(shared, receipt, confirmed=True) == 201
    assert await opens(skill_id)
    await rescan(shared, skill_id)
    assert await opens(skill_id)


@inspected
async def test_a_marketplace_version_asks_about_the_change_it_replaces(
    shared: Shared, tmp_path: Path
) -> None:
    async with TestSession() as db:
        item, published = await _make_published_skill_item(
            db, storage_path=tmp_path / "marketplace-versions" / "v1"
        )
        await db.commit()
        chosen = {"item_id": str(item.id), "version_id": str(published.id)}
    shared.allowed.add((f"user:{OWNER}", "cap_create_skill", f"organization:{TEST_ORG_ID}"))
    shared.allowed |= {
        (f"user:{OWNER}", held, f"marketplace_item:{chosen['item_id']}")
        for held in ("can_view", "can_install")
    }

    async def receive(**target: str) -> Response:
        shared.act_as(OWNER)
        receipt = await shared.client.post(
            f"{ROOT}/marketplace",
            headers={"Idempotency-Key": uuid4().hex},
            json={**chosen, **target},
        )
        assert receipt.status_code == 202, receipt.text
        await run_job()
        return receipt

    first = await receive()
    assert await commit(shared, first, confirmed=True) == 201
    made = (await shared.client.get(f"{ROOT}/{first.json()['id']}")).json()["result"]
    skill_id = made["skill_id"]
    await bind(skill_id)
    await shared.share(skill_id, "editor")
    saved = await save(shared, skill_id, "tools", await version(skill_id))
    assert saved.status_code == 200, saved.text
    await run_job()
    receipt = await receive(
        install_mode="overwrite_existing", installation_id=made["marketplace_installation_id"]
    )
    view = (await shared.client.get(f"{ROOT}/{receipt.json()['id']}")).json()
    assert "owner_check" in view["decision_reasons"]
    assert await commit(shared, receipt, confirmed=True) == 201
    await rescan(shared, skill_id)
    assert await opens(skill_id)


@inspected
async def test_the_owner_reads_the_change_before_confirming_it(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    assert await put(shared, skill_id, "notes.md", "둘") == 200
    await run_job()
    changed = (await stored(skill_id)).current_revision_id
    files = f"/api/skills/{skill_id}/revisions/{changed}/files"
    assert (await shared.client.get(files)).status_code == 409
    shared.act_as(OWNER)
    listed = (await shared.client.get(files)).json()
    assert "notes.md" in [file["path"] for file in listed["files"]]
    read = await shared.client.get(f"{files}/content", params={"path": "notes.md"})
    assert (read.status_code, read.json().get("content")) == (200, "둘")
    for closed in ("files/notes.md", "export"):
        assert (await shared.client.get(f"/api/skills/{skill_id}/{closed}")).status_code == 409


@inspected
async def test_restoring_a_deleted_accounts_version_still_waits(shared: Shared) -> None:
    skill_id = await shared.create("package", "editor")
    first = (await stored(skill_id)).current_revision_id
    assert await put(shared, skill_id, "notes.md", "둘") == 200
    await run_job()
    changed = (await stored(skill_id)).current_revision_id
    shared.act_as(OWNER)
    restore = f"/api/skills/{skill_id}/revisions/{{}}/rollback"
    assert (await shared.client.post(restore.format(first))).status_code == 200
    await run_job()
    await bind(skill_id)
    async with TestSession() as db:
        await delete_user(db, EDITOR)
        await db.commit()
    assert (await shared.client.post(restore.format(changed))).status_code == 200
    await run_job()
    assert not await opens(skill_id)


async def test_a_share_taken_back_stops_the_next_save(shared: Shared) -> None:
    skill_id = await shared.create("package", "editor")
    before = (await stored(skill_id)).current_revision_id
    shared.allowed = {held for held in shared.allowed if held[0] != f"user:{EDITOR}"}
    async with TestSession() as db:
        await db.execute(delete(ResourceGrant).where(ResourceGrant.principal_id == EDITOR))
        await db.commit()
    shared.act_as(EDITOR)
    assert await put(shared, skill_id, "notes.md", "둘") == 404
    assert (await stored(skill_id)).current_revision_id == before


async def test_a_decision_never_reaches_another_organization(shared: Shared) -> None:
    skill_id = UUID(await shared.create("package", "editor"))
    elsewhere = replace(unit_context(EDITOR), org_id=OTHER_ORG_ID)
    async with TestSession() as db:
        db.add(OrganizationMember(org_id=OTHER_ORG_ID, tenant_id=TEST_TENANT_ID, user_id=EDITOR))
        await db.flush()
        with pytest.raises(AppError) as refused:
            await load_for_change(db, skill_id, AllowedSkill(skill_id, elsewhere))
        assert refused.value.status == 404


@pytest.mark.parametrize("name", list(SAVES))
async def test_nothing_is_saved_while_permissions_cannot_be_decided(
    shared: Shared, name: str
) -> None:
    skill_id = await shared.create(SAVES[name][0], "manager")
    before = (await stored(skill_id)).current_revision_id
    down = AuthzService(DownAuthz(), mode="enforce")
    shared.app.dependency_overrides[get_authz] = lambda: down
    refused = await save(shared, skill_id, name, await version(skill_id))
    assert refused.status_code == 503, refused.text
    assert (await shared.client.delete(f"/api/skills/{skill_id}")).status_code == 503
    assert (await stored(skill_id)).current_revision_id == before


async def test_an_editor_keeps_evaluation_cases_but_only_the_owner_runs_them(
    shared: Shared,
) -> None:
    skill_id = await shared.create("package", "editor")
    url = f"/api/skills/{skill_id}/evaluations"
    made = await shared.client.post(url, json={"name": "a", "evals": [{"input": "x"}]})
    assert made.status_code == 201, made.text
    run = await shared.client.post(f"{url}/{made.json()['id']}/runs", json={})
    assert run.status_code == (409 if shared.inspected else 404), run.text
