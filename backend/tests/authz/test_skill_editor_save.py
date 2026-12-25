"""A member with edit permission saves a skill someone else owns, on every path of its screen."""

from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.service_types import AuthzMode
from app.config import settings
from app.exceptions import AppError
from app.models.audit_event import AuditEvent
from app.models.organization import OrganizationMember
from app.skills import service
from app.skills.change_scope import AllowedSkill
from app.skills.creation import TextSkillCreation
from app.skills.intake import scanner
from tests.authz.d04_support import seed_scope
from tests.authz.shared_skill_support import (
    EDITOR,
    OWNER,
    ROOT,
    SAVES,
    Shared,
    body,
    run_job,
    safe,
    save,
    shared,
    stored,
    version,
)
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TestSession

__all__ = ["shared"]


@pytest.mark.parametrize("name", list(SAVES))
async def test_an_editor_saves_a_skill_they_do_not_own(shared: Shared, name: str) -> None:
    skill_id = await shared.create(SAVES[name][0], "editor")
    before = await stored(skill_id)
    saved = await save(shared, skill_id, name, await version(skill_id))
    assert saved.status_code in (200, 201), saved.text
    after = await stored(skill_id)
    assert after.current_revision_id != before.current_revision_id
    assert after.user_id == OWNER
    async with TestSession() as db:
        actors = await db.scalars(
            select(AuditEvent.actor_user_id).where(
                AuditEvent.action == "skill_revision.create",
                AuditEvent.target_id == str(after.current_revision_id),
            )
        )
        assert set(actors) == {EDITOR}


@pytest.mark.parametrize("name", list(SAVES))
@pytest.mark.parametrize(
    ("mode", "role", "code"), [("enforce", "viewer", 403), ("legacy", "editor", 404)]
)
async def test_others_still_cannot_save(
    shared: Shared, name: str, mode: AuthzMode, role: str, code: int
) -> None:
    skill_id = await shared.create(SAVES[name][0], role)
    before = await stored(skill_id)
    shared.mode = mode
    shared.act_as(EDITOR)
    refused = await save(shared, skill_id, name, await version(skill_id))
    assert refused.status_code == code, refused.text
    assert (await stored(skill_id)).current_revision_id == before.current_revision_id


@pytest.mark.parametrize("kind", ["text", "package"])
async def test_editor_and_owner_restore_each_others_versions(shared: Shared, kind: str) -> None:
    skill_id = await shared.create(kind, "editor")
    url = f"/api/skills/{skill_id}"
    first = (await stored(skill_id)).current_revision_id
    change = "body" if kind == "text" else "file"
    assert (await save(shared, skill_id, change, await version(skill_id))).status_code == 200
    second = (await stored(skill_id)).current_revision_id
    if shared.inspected:
        await run_job()
    restored = await shared.client.post(f"{url}/revisions/{first}/rollback")
    assert restored.status_code == 200, restored.text
    shared.act_as(OWNER)
    restored = await shared.client.post(f"{url}/revisions/{second}/rollback")
    assert restored.status_code == 200, restored.text


async def test_a_manager_deletes_and_an_editor_does_not(shared: Shared) -> None:
    managed = await shared.create("text", "manager")
    assert (await shared.client.delete(f"/api/skills/{managed}")).status_code == 204
    edited = await shared.create("text", "editor")
    assert (await shared.client.delete(f"/api/skills/{edited}")).status_code == 403


@pytest.mark.parametrize("shared", [True], indirect=True)
async def test_a_saved_change_waits_for_its_inspection_and_the_owner_confirms_a_warning(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_id = await shared.create("text", "editor")
    url = f"/api/skills/{skill_id}"

    async def caution(root, profile):
        return {**await safe(root, profile), "score": 40, "recommendation": "CAUTION"}

    assert (await save(shared, skill_id, "body", await version(skill_id))).status_code == 200
    waiting = await shared.client.get(url)
    assert (waiting.status_code, waiting.json()["error"]["code"]) == (409, "skill_held")
    await run_job()
    assert (await shared.client.get(url)).status_code == 200

    monkeypatch.setattr(scanner, "scan", caution)
    assert (await save(shared, skill_id, "name", await version(skill_id))).status_code == 200
    await run_job()
    assert (await shared.client.get(url)).status_code == 409
    shared.act_as(OWNER)
    intake = (await shared.client.get(f"{url}/inspection")).json()["intake_id"]
    view = (await shared.client.get(f"{ROOT}/{intake}")).json()
    assert view["decision"] == "confirm", view
    proof = {name: view[name] for name in ("report_digest", "decision_digest")}
    confirmed = await shared.client.post(
        f"{url}/inspection/confirm",
        headers={"Idempotency-Key": "confirm"},
        json={**proof, "confirmed": True},
    )
    assert confirmed.status_code < 300, confirmed.text
    shared.act_as(EDITOR)
    assert (await shared.client.get(url)).status_code == 200


@pytest.mark.parametrize("mode", ["enforce", "legacy"])
@pytest.mark.parametrize("kind", ["text", "package"])
async def test_a_new_owner_inspects_saves_and_restores_a_transferred_skill(
    shared: Shared, kind: str, mode: AuthzMode
) -> None:
    skill_id = await shared.create(kind, "viewer")
    url = f"/api/skills/{skill_id}"
    first = (await stored(skill_id)).current_revision_id
    shared.mode = mode
    shared.act_as(OWNER)
    moved = await shared.client.post(
        f"/api/resources/skill/{skill_id}/transfer", json={"new_owner_id": str(EDITOR)}
    )
    assert moved.status_code == 200, moved.text
    shared.allow(EDITOR, "owner", skill_id)
    shared.act_as(EDITOR)
    if shared.inspected:
        again = await shared.client.post(
            f"{url}/inspection/rescan", headers={"Idempotency-Key": "again"}
        )
        assert again.status_code == 202, again.text
        await run_job()
        state = (await shared.client.get(f"{url}/inspection")).json()
        assert state["hold_state"] == "active"
    change = "body" if kind == "text" else "file"
    saved = await save(shared, skill_id, change, await version(skill_id))
    assert saved.status_code == 200, saved.text
    restored = await shared.client.post(f"{url}/revisions/{first}/rollback")
    assert restored.status_code == 200, restored.text


CHANGES: dict[str, Callable] = {
    "metadata": lambda db, skill, scope: service.update_metadata(
        db, skill=skill, context=scope, name="바뀜"
    ),
    "body": lambda db, skill, scope: service.update_text_content(
        db, skill=skill, content=body("바뀜"), context=scope
    ),
    "delete": lambda db, skill, scope: service.delete_skill(db, skill, scope),
}


@pytest.mark.usefixtures("legacy_skill_policy")
@pytest.mark.parametrize("change", list(CHANGES))
async def test_a_decision_opens_one_skill_for_a_current_member(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    await seed_scope(db)
    decided, other = [
        await service.create_text_skill(
            db, TextSkillCreation(name, None, "메모", body("하나")), unit_context(OWNER)
        )
        for name in ("decided", "other")
    ]
    await db.commit()
    scope = AllowedSkill(decided.id, unit_context(EDITOR))
    with pytest.raises(AppError) as refused:
        await CHANGES[change](db, other, scope)
    assert refused.value.status == 404
    await db.execute(
        update(OrganizationMember)
        .where(OrganizationMember.user_id == EDITOR, OrganizationMember.org_id == TEST_ORG_ID)
        .values(status="removed")
    )
    await db.commit()
    with pytest.raises(AppError) as refused:
        await CHANGES[change](db, decided, scope)
    assert refused.value.status in (403, 404)
    kept = await stored(str(decided.id))
    assert (kept.name, kept.content_hash) == ("decided", decided.content_hash)


async def test_the_answer_says_who_owns_the_skill(shared: Shared) -> None:
    skill_id = await shared.create("text", "editor")
    for user_id, owns in ((EDITOR, False), (OWNER, True)):
        shared.act_as(user_id)
        one = (await shared.client.get(f"/api/skills/{skill_id}")).json()
        listed = (await shared.client.get("/api/skills")).json()
        assert one["is_owner"] is owns
        assert [row["is_owner"] for row in listed if row["id"] == skill_id] == [owns]
