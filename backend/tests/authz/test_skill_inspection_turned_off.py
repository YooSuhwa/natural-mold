"""Turning inspection off opens what its company could use, not what an inspection refused."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.exceptions import AppError
from app.models.marketplace import MarketplaceVersion
from app.models.organization import Tenant
from app.models.skill import Skill
from app.models.skill_intake import (
    PlatformSkillInspection,
    SkillCatalogVerdict,
    SkillInspection,
    SkillInstallation,
    SkillIntake,
)
from app.models.skill_revision import SkillRevision
from app.skills.intake import evidence, policy, scanner, workflow
from app.skills.runtime_dict import to_runtime_dict
from app.storage.paths import resolve_company_data_path
from tests.authz.shared_skill_support import (
    EDITOR,
    OWNER,
    Shared,
    body,
    run_job,
    safe,
    save,
    shared,
    stored,
    version,
)
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TestSession
from tests.test_marketplace_install import _make_published_skill_item

__all__ = ["shared"]

pytestmark = pytest.mark.parametrize("shared", [True], indirect=True, ids=["inspected"])
OPEN, CLOSED = 200, 409
INTAKES = "/api/skill-intakes"


async def choose(**rules: object) -> None:
    """What the company's administrator saves: every save is a new version of the rules."""
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, TEST_TENANT_ID)
        saved = policy.Policy.model_validate((tenant.settings or {}).get("skill_intake", {}))
        changed = policy.Policy.model_validate(
            {**saved.model_dump(mode="json"), **rules, "version": saved.version + 1}
        )
        tenant.settings = {
            **(tenant.settings or {}),
            "skill_intake": changed.model_dump(mode="json"),
        }
        await db.commit()


def reports(monkeypatch: pytest.MonkeyPatch, **found: object) -> None:
    async def scan(root, profile):
        return {**await safe(root, profile), **found}

    monkeypatch.setattr(scanner, "scan", scan)


BLOCKED = {"findings": [{"rule_id": "TT3", "severity": "CRITICAL", "file": "SKILL.md"}]}
CAUTION = {"score": 40, "recommendation": "CAUTION"}
UNFINISHED = {"complete": False, "execution_successful": False}


async def reads(shared: Shared, skill_id: str, user: UUID) -> int:
    shared.act_as(user)
    text = (await stored(skill_id)).kind == "text"
    url = f"/api/skills/{skill_id}/{'content' if text else 'files'}"
    reply = await shared.client.get(url)
    if reply.status_code != OPEN:
        assert reply.json()["error"]["code"] == "skill_held"
    listed = {row["id"] for row in (await shared.client.get("/api/skills")).json()}
    if user == EDITOR:
        assert (skill_id in listed) == (reply.status_code == OPEN)
    return reply.status_code


async def runs(skill_id: str, user: UUID) -> int:
    """What every run asks before it mounts a skill: chat, schedule, workflow and API."""
    async with TestSession() as db:
        skill = await db.get_one(Skill, UUID(skill_id))
        ctx = unit_context(user)
        try:
            proof = await evidence.verify(db, ctx, skill)
            mounted = {**to_runtime_dict(skill), **({"inspection": proof.plan()} if proof else {})}
            await evidence.guard_runtime(db, ctx, [mounted])
        except AppError as error:
            assert error.code == "skill_held"
            return CLOSED
        return OPEN


async def both(shared: Shared, skill_id: str) -> set[int]:
    people = (OWNER, EDITOR)
    return {await reads(shared, skill_id, user) for user in people} | {
        await runs(skill_id, user) for user in people
    }


async def change(shared: Shared, skill_id: str, user: UUID, *, inspect: bool = True) -> None:
    shared.act_as(user)
    name = "body" if (await stored(skill_id)).kind == "text" else "file"
    saved = await save(shared, skill_id, name, await version(skill_id))
    assert saved.status_code == 200, saved.text
    if inspect:
        await run_job()


async def restore(shared: Shared, skill_id: str, revision: UUID | None) -> None:
    shared.act_as(OWNER)
    done = await shared.client.post(f"/api/skills/{skill_id}/revisions/{revision}/rollback")
    assert done.status_code == 200, done.text


async def rewrite(shared: Shared, skill_id: str) -> None:
    shared.act_as(OWNER)
    url = f"/api/skills/{skill_id}/content"
    fixed = await shared.client.put(url, json={"content": body("고친 내용")})
    assert fixed.status_code == 200, fixed.text


@pytest.mark.parametrize("mode", ["off", "observe"])
@pytest.mark.parametrize("kind", ["text", "package", "keyed"])
async def test_a_skill_the_inspection_allowed_stays_usable(
    shared: Shared, kind: str, mode: str
) -> None:
    skill_id = await shared.create(kind, "editor")
    assert await both(shared, skill_id) == {OPEN}
    await choose(mode=mode)
    assert await both(shared, skill_id) == {OPEN}
    await change(shared, skill_id, OWNER, inspect=mode == "observe")
    assert await both(shared, skill_id) == {OPEN}


async def test_a_version_nobody_inspected_opens_as_any_other_skill_does(shared: Shared) -> None:
    skill_id = await shared.create("text", "editor")
    await change(shared, skill_id, EDITOR, inspect=False)
    assert await reads(shared, skill_id, OWNER) == CLOSED
    await choose(mode="off")
    assert await both(shared, skill_id) == {OPEN}


async def test_a_version_allowed_before_authors_were_recorded_stays_usable(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    async with TestSession() as db:
        current = (await stored(skill_id)).current_revision_id
        revision = await db.get_one(SkillRevision, current)
        revision.user_id = EDITOR
        revision.metadata_json = {
            key: value
            for key, value in (revision.metadata_json or {}).items()
            if key != "owner_check"
        }
        await db.commit()
    assert await both(shared, skill_id) == {OPEN}
    await choose(mode="off")
    assert await both(shared, skill_id) == {OPEN}


async def test_another_copy_waiting_for_a_reviewer_does_not_close_the_allowed_one(
    shared: Shared,
) -> None:
    skill_id = await shared.create("text", "editor")
    async with TestSession() as db:
        first = await db.scalar(select(SkillIntake).where(SkillIntake.inspection_id.is_not(None)))
        assert first and first.state == "committed"
        columns = {c.key: getattr(first, c.key) for c in SkillIntake.__table__.columns}
        again = {"id": uuid4(), "key": uuid4().hex, "state": "awaiting_review"}
        db.add(SkillIntake(**{**columns, **again, "created_at": workflow.now()}))
        await db.commit()
    await choose(mode="off")
    assert await both(shared, skill_id) == {OPEN}


async def test_a_change_the_owner_has_yet_to_confirm_stays_closed_before_its_inspection(
    shared: Shared,
) -> None:
    skill_id = await shared.create("keyed", "editor")
    await change(shared, skill_id, EDITOR, inspect=False)
    await choose(mode="off")
    assert await both(shared, skill_id) == {CLOSED}


@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "before-records"])
async def test_an_inspection_that_could_not_finish_refused_nothing(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, recorded: bool
) -> None:
    skill_id = await shared.create("text", "editor")
    reports(monkeypatch, **UNFINISHED)
    await change(shared, skill_id, EDITOR)
    if not recorded:
        async with TestSession() as db:
            row = await db.scalar(select(SkillIntake).filter_by(target_id=UUID(skill_id)))
            assert row and row.result
            row.result = None
            await db.commit()
    await choose(mode="off")
    assert await both(shared, skill_id) == {OPEN}


async def refuse(shared: Shared, monkeypatch: pytest.MonkeyPatch, reason: str) -> str:
    """A skill whose current version an inspection did not let through."""
    skill_id = await shared.create("keyed" if reason == "owner" else "text", "editor")
    if reason in ("review", "review again"):
        await choose(review_all=True)
    if reason in ("blocked", "blocked and unfinished"):
        reports(monkeypatch, **BLOCKED, **(UNFINISHED if "unfinished" in reason else {}))
    if reason == "caution":
        reports(monkeypatch, **CAUTION)
    await change(shared, skill_id, EDITOR if reason == "owner" else OWNER)
    return skill_id


REASONS = ["blocked", "blocked and unfinished", "review", "caution", "owner"]


@pytest.mark.parametrize("mode", ["off", "observe"])
@pytest.mark.parametrize("reason", REASONS)
async def test_a_version_that_was_not_let_through_stays_closed(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, reason: str, mode: str
) -> None:
    skill_id = await refuse(shared, monkeypatch, reason)
    await choose(mode=mode, review_all=False)
    assert await both(shared, skill_id) == {CLOSED}


@pytest.mark.parametrize("reason", REASONS)
async def test_time_and_another_look_do_not_open_it(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    skill_id = await refuse(shared, monkeypatch, reason)
    shared.act_as(OWNER)
    again = await shared.client.post(
        f"/api/skills/{skill_id}/inspection/rescan", headers={"Idempotency-Key": uuid4().hex}
    )
    assert again.status_code == 202, again.text
    async with TestSession() as db:
        for row in await db.scalars(
            select(SkillIntake).where(SkillIntake.inspection_id.is_not(None))
        ):
            row.expires_at = workflow.now()
        await db.commit()
        await workflow.purge(db)
    await choose(mode="off")
    assert await both(shared, skill_id) == {CLOSED}


async def test_a_reviewers_refusal_stays(shared: Shared, monkeypatch: pytest.MonkeyPatch) -> None:
    skill_id = await refuse(shared, monkeypatch, "review")
    refused = await stored(skill_id)
    async with TestSession() as db:
        row = await db.scalar(select(SkillIntake).filter_by(target_id=UUID(skill_id)))
        assert row and row.state == "ready"
        row.state = "rejected"
        await db.commit()
    await choose(mode="off", review_all=False)
    assert await both(shared, skill_id) == {CLOSED}
    await rewrite(shared, skill_id)
    assert await both(shared, skill_id) == {OPEN}
    await restore(shared, skill_id, refused.current_revision_id)
    assert await both(shared, skill_id) == {CLOSED}


async def test_refused_files_stay_closed_under_another_version_or_name(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_id = await shared.create("text", "editor")
    allowed = (await stored(skill_id)).current_revision_id
    reports(monkeypatch, **BLOCKED)
    await change(shared, skill_id, OWNER)
    refused = (await stored(skill_id)).current_revision_id
    await choose(mode="off")
    shared.act_as(OWNER)
    renamed = await shared.client.patch(f"/api/skills/{skill_id}", json={"description": "새 설명"})
    assert renamed.status_code == 200, renamed.text
    assert await both(shared, skill_id) == {CLOSED}
    await restore(shared, skill_id, allowed)
    assert await both(shared, skill_id) == {OPEN}
    await restore(shared, skill_id, refused)
    assert await both(shared, skill_id) == {CLOSED}
    await rewrite(shared, skill_id)
    assert await both(shared, skill_id) == {OPEN}


async def test_the_owner_goes_back_to_the_version_they_confirmed(shared: Shared) -> None:
    skill_id = await shared.create("keyed", "editor")
    confirmed = (await stored(skill_id)).current_revision_id
    await change(shared, skill_id, EDITOR)
    await choose(mode="off")
    assert await both(shared, skill_id) == {CLOSED}
    await restore(shared, skill_id, confirmed)
    assert await both(shared, skill_id) == {OPEN}


async def test_a_stopped_company_stays_closed(shared: Shared) -> None:
    skill_id = await shared.create("text", "editor")
    await choose(mode="off", execution_stopped=True)
    assert await both(shared, skill_id) == {CLOSED}
    await choose(execution_stopped=False)
    assert await both(shared, skill_id) == {OPEN}


async def test_files_replaced_without_a_new_version_open_as_any_other_skill_does(
    shared: Shared,
) -> None:
    """Marketplace updates used to write the files without a version."""
    skill_id = await shared.create("text", "editor")
    await choose(mode="off")
    skill = await stored(skill_id)
    assert skill.storage_path
    resolve_company_data_path(skill.storage_path, skill.tenant_id).write_text("changed")
    assert await both(shared, skill_id) == {OPEN}


async def older() -> None:
    """Everything inspected so far happened an hour earlier."""
    async with TestSession() as db:
        for row in await db.scalars(select(SkillIntake)):
            row.created_at -= timedelta(hours=1)
        await db.commit()


@pytest.mark.parametrize("ends", ["as it was", "expired"])
@pytest.mark.parametrize("reason", ["blocked", "review", "caution"])
async def test_files_another_intake_did_not_let_through_stay_closed(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, reason: str, ends: str
) -> None:
    skill_id = await shared.create("text", "editor")
    await older()
    if reason == "review":
        await choose(review_all=True)
    else:
        reports(monkeypatch, **(BLOCKED if reason == "blocked" else CAUTION))
    shared.act_as(OWNER)
    draft = {"name": "memo2", "description": "메모", "content": body("고친 내용")}
    sent = await shared.client.post(
        f"{INTAKES}/text", headers={"Idempotency-Key": uuid4().hex}, json=draft
    )
    assert sent.status_code == 202, sent.text
    await run_job()
    if ends == "expired":
        async with TestSession() as db:
            row = await db.get_one(SkillIntake, UUID(sent.json()["id"]))
            row.expires_at = workflow.now()
            await db.commit()
            await workflow.purge(db)
    await choose(mode="off")
    await rewrite(shared, skill_id)
    assert await both(shared, skill_id) == {CLOSED}


async def test_leaving_the_same_files_unconfirmed_elsewhere_keeps_a_confirmed_skill_open(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    reports(monkeypatch, **CAUTION)
    skill_id = await shared.create("text", "editor")
    skill = await stored(skill_id)
    assert skill.storage_path
    text = resolve_company_data_path(skill.storage_path, skill.tenant_id).read_text()
    await older()
    shared.act_as(OWNER)
    sent = await shared.client.post(
        f"{INTAKES}/text",
        headers={"Idempotency-Key": uuid4().hex},
        json={"name": "memo2", "description": "메모", "content": text},
    )
    assert sent.status_code == 202, sent.text
    await run_job()
    await choose(mode="off")
    renamed = await shared.client.patch(f"/api/skills/{skill_id}", json={"description": "새 설명"})
    assert renamed.status_code == 200, renamed.text
    assert await both(shared, skill_id) == {OPEN}


@pytest.mark.parametrize("held", [True, False])
async def test_a_newer_inspection_does_not_hide_what_held_an_older_one(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    """The newer one takes over the installation; the older has no decision recorded."""
    if held:
        skill_id = await refuse(shared, monkeypatch, "review")
    else:
        skill_id = await shared.create("text", "editor")
        await choose(mode="observe")
        await change(shared, skill_id, OWNER)
    await older()
    async with TestSession() as db:
        for row in await db.scalars(select(SkillIntake).filter_by(target_id=UUID(skill_id))):
            row.result = None
        skill = await db.get_one(Skill, UUID(skill_id))
        await workflow.submit(db, unit_context(OWNER), "again", "existing", skill, scheduled=True)
        await db.commit()
    if not held:
        await run_job()
    await choose(mode="off", **RELAXED)
    assert await both(shared, skill_id) == ({CLOSED} if held else {OPEN})


@pytest.mark.parametrize("again", ["observed", "unfinished"])
async def test_another_look_does_not_replace_what_was_decided(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, again: str
) -> None:
    skill_id = await refuse(shared, monkeypatch, "review")
    async with TestSession() as db:
        found = await db.scalar(select(SkillIntake).filter_by(target_id=UUID(skill_id)))
        assert found
        url = f"{INTAKES}/{found.id}"
    shared.act_as(OWNER)
    seen = (await shared.client.get(url)).json()
    asked = await shared.client.post(
        f"{url}/review-request",
        headers={"Idempotency-Key": uuid4().hex},
        json={key: seen[key] for key in ("report_digest", "decision_digest")},
    )
    assert asked.status_code == 202, asked.text
    if again == "observed":
        await choose(mode="observe")
    else:
        await choose()
        reports(monkeypatch, **UNFINISHED)
    retried = await shared.client.post(f"{url}/retry", headers={"Idempotency-Key": uuid4().hex})
    assert retried.status_code == 202, retried.text
    await run_job()
    if again == "unfinished":
        await choose(mode="off")
    renamed = await shared.client.patch(f"/api/skills/{skill_id}", json={"description": "새 설명"})
    assert renamed.status_code == 200, renamed.text
    assert await both(shared, skill_id) == {CLOSED}


@pytest.mark.parametrize("mode", ["off", "observe"])
async def test_a_safe_version_observed_before_records_stays_usable(
    shared: Shared, mode: str
) -> None:
    skill_id = await shared.create("text", "editor")
    await choose(mode="observe")
    await change(shared, skill_id, OWNER)
    async with TestSession() as db:
        row = await db.scalar(select(SkillIntake).filter_by(target_id=UUID(skill_id)))
        assert row and row.state == "ready"
        row.result = None
        await db.commit()
    await choose(mode=mode)
    assert await both(shared, skill_id) == {OPEN}


@pytest.mark.parametrize("passed", [False, True], ids=["within", "passed"])
async def test_a_version_in_its_grace_period_keeps_that_time(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    await choose(rescan_auto_hold=False)
    skill_id = await shared.create("text", "editor")
    await older()
    reports(monkeypatch, **CAUTION)
    async with TestSession() as db:
        skill = await db.get_one(Skill, UUID(skill_id))
        await workflow.submit(
            db, unit_context(OWNER), "scheduled", "existing", skill, scheduled=True
        )
    await run_job()
    assert await both(shared, skill_id) == {OPEN}
    async with TestSession() as db:
        link = await db.scalar(select(SkillInstallation).filter_by(skill_id=UUID(skill_id)))
        assert link and link.hold_state == "grace"
        if passed:
            link.grace_until = workflow.now()
            await db.commit()
    await choose(mode="off")
    assert await both(shared, skill_id) == ({CLOSED} if passed else {OPEN})


async def test_a_version_the_company_held_stays_closed(shared: Shared) -> None:
    skill_id = await shared.create("text", "editor")
    async with TestSession() as db:
        link = await db.scalar(select(SkillInstallation).filter_by(skill_id=UUID(skill_id)))
        assert link and link.hold_state == "active"
        link.hold_state = "held"
        await db.commit()
    await choose(mode="off")
    assert await both(shared, skill_id) == {CLOSED}


async def test_refused_files_written_under_an_allowed_version_stay_closed(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_id = await shared.create("text", "editor")
    allowed = (await stored(skill_id)).current_revision_id
    reports(monkeypatch, **BLOCKED)
    await change(shared, skill_id, OWNER)
    await choose(mode="off")
    async with TestSession() as db:
        skill = await db.get_one(Skill, UUID(skill_id))
        skill.current_revision_id = allowed
        await db.commit()
    assert await both(shared, skill_id) == {CLOSED}


RELAXED: dict[str, object] = {"review_all": False, "caution": "confirm", "always_block_rules": []}


@pytest.mark.parametrize("ends", ["as it was", "expired", "cancelled", "retried"])
@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "before-records"])
@pytest.mark.parametrize("reason", ["review", "caution", "listed rule"])
async def test_relaxed_rules_and_a_new_version_do_not_open_refused_files(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, reason: str, recorded: bool, ends: str
) -> None:
    skill_id = await shared.create("text", "editor")
    if reason == "review":
        await choose(review_all=True)
    elif reason == "caution":
        reports(monkeypatch, **CAUTION)
    else:
        await choose(always_block_rules=["XX1"])
        reports(monkeypatch, findings=[{"rule_id": "XX1", "severity": "LOW", "file": "SKILL.md"}])
    await change(shared, skill_id, OWNER)
    async with TestSession() as db:
        row = await db.scalar(select(SkillIntake).filter_by(target_id=UUID(skill_id)))
        assert row and row.state in ("ready", "blocked")
        if not recorded:
            row.result = None
        if ends == "expired":
            row.expires_at = workflow.now()
        if ends == "cancelled":
            row.state = "canceled"
        if ends == "retried" and recorded:
            await workflow.enqueue(db, unit_context(OWNER), row)
            row.state = "canceled"
        await db.commit()
        if ends == "expired":
            await workflow.purge(db)
    await choose(mode="off", **RELAXED)
    assert await both(shared, skill_id) == {CLOSED}
    shared.act_as(OWNER)
    renamed = await shared.client.patch(f"/api/skills/{skill_id}", json={"description": "새 설명"})
    assert renamed.status_code == 200, renamed.text
    assert await both(shared, skill_id) == {CLOSED}


@pytest.mark.parametrize("found", [CAUTION, BLOCKED], ids=["caution", "blocked"])
async def test_what_a_company_only_observes_closes_nothing(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, found: dict[str, object]
) -> None:
    skill_id = await shared.create("text", "editor")
    await choose(mode="observe")
    reports(monkeypatch, **found)
    await change(shared, skill_id, OWNER)
    assert await both(shared, skill_id) == {OPEN}
    async with TestSession() as db:
        row = await db.scalar(select(SkillIntake).filter_by(target_id=UUID(skill_id)))
        assert row
        row.state = "rejected"
        await db.commit()
    assert await both(shared, skill_id) == {CLOSED}
    await rewrite(shared, skill_id)
    await run_job()
    assert await both(shared, skill_id) == {OPEN}


async def test_what_the_owner_confirmed_later_stays_open_under_another_name(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_id = await shared.create("text", "editor")
    async with TestSession() as db:
        first = await db.scalar(select(SkillIntake).where(SkillIntake.inspection_id.is_not(None)))
        assert first and first.state == "committed"
        columns = {c.key: getattr(first, c.key) for c in SkillIntake.__table__.columns}
        earlier = {"id": uuid4(), "key": uuid4().hex, "state": "ready", "result": None}
        columns |= {"target_id": UUID(skill_id), "created_at": first.created_at - timedelta(1)}
        db.add(SkillIntake(**{**columns, **earlier}))
        await db.commit()
    await choose(mode="off")
    shared.act_as(OWNER)
    renamed = await shared.client.patch(f"/api/skills/{skill_id}", json={"description": "새 설명"})
    assert renamed.status_code == 200, renamed.text
    assert await both(shared, skill_id) == {OPEN}


async def test_the_owner_reads_the_files_of_the_current_version(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_id = await shared.create("text", "editor")
    await choose(mode="off")

    async def history() -> int:
        shared.act_as(OWNER)
        current = (await stored(skill_id)).current_revision_id
        url = f"/api/skills/{skill_id}/revisions/{current}/files"
        return (await shared.client.get(url)).status_code

    assert await history() == OPEN
    await choose(mode="enforce")
    reports(monkeypatch, **BLOCKED)
    await change(shared, skill_id, OWNER)
    await choose(mode="off")
    assert await history() == CLOSED


async def test_what_only_the_company_may_use_is_not_shared_further(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def published(skill_id: str) -> bool:
        async with TestSession() as db:
            try:
                skill = await db.get_one(Skill, UUID(skill_id))
                await evidence.verify(db, unit_context(OWNER), skill, publish=True)
            except AppError:
                return False
            return True

    await choose(do_not_install="review")
    skill_id = await shared.create("text", "editor")
    await choose(mode="off")
    assert await published(skill_id)
    async with TestSession() as db:
        item = await db.scalar(select(SkillInspection))
        assert item
        item.report = {**item.report, "score": 90, "recommendation": "DO_NOT_INSTALL"}
        await db.commit()
    assert await both(shared, skill_id) == {OPEN}
    assert not await published(skill_id)


async def test_turning_it_on_again_asks_for_a_new_inspection(shared: Shared) -> None:
    skill_id = await shared.create("text", "editor")
    await choose(mode="off")
    assert await both(shared, skill_id) == {OPEN}
    await choose(mode="enforce")
    assert await reads(shared, skill_id, EDITOR) == CLOSED
    shared.act_as(OWNER)
    again = await shared.client.post(
        f"/api/skills/{skill_id}/inspection/rescan", headers={"Idempotency-Key": uuid4().hex}
    )
    assert again.status_code == 202, again.text
    await run_job()
    assert await both(shared, skill_id) == {OPEN}


async def test_a_platform_original_the_platform_held_stays_closed(shared: Shared, tmp_path) -> None:
    skill_id = await shared.create("text", "editor")
    async with TestSession() as db:
        _, original = await _make_published_skill_item(db, storage_path=tmp_path / "original")
        assert isinstance(original, MarketplaceVersion)
        seen = PlatformSkillInspection(
            version_id=original.id,
            fingerprint="f" * 64,
            content_hash="0" * 64,
            report={},
            report_digest="0" * 64,
        )
        db.add(seen)
        await db.flush()
        db.add(
            SkillCatalogVerdict(
                version_id=original.id,
                inspection_id=seen.id,
                status="held",
                fingerprint="f" * 64,
                content_hash="0" * 64,
                profile_digest="0" * 64,
                expires_at=workflow.now(),
            )
        )
        skill = await db.get_one(Skill, UUID(skill_id))
        skill.is_system = True
        skill.source_marketplace_version_id = original.id
        await db.commit()
    await choose(mode="off")
    assert await reads(shared, skill_id, OWNER) == CLOSED
    async with TestSession() as db:
        verdict = await db.scalar(select(SkillCatalogVerdict))
        assert verdict
        verdict.status = "eligible"
        await db.commit()
    assert await reads(shared, skill_id, OWNER) == OPEN
