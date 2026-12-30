from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.agent_runtime.moldy_platform import ReadRequest
from app.exceptions import AppError
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.services.moldy_history import Frame, answer, visible_chain
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


def frame(i: int, text: str, role: str = "user"):
    return Frame(i, str(i), role, text, datetime(2026, 12, 1, tzinfo=UTC), str(uuid4()))


def test_long_main_recall_keeps_source_ids_and_ignores_unrelated_turns():
    rows = [
        frame(
            i,
            f"결정: 소식지 {i // 10}호 발송일 = {i // 10 % 28 + 1}일"
            if i % 10 == 0
            else "긴 대화 내용",
        )
        for i in range(1000)
    ]
    for i in range(100):
        result = answer(rows, ReadRequest(kind="decisions", query=f"소식지 {i}호"))
        assert len(result["items"]) == 1
        assert result["items"][0]["text"] == rows[i * 10].text
        assert result["items"][0]["ref"] == rows[i * 10].ref
    result = answer(rows, ReadRequest(kind="history", query="긴 대화"))
    assert len(result["items"]) == 10 and result["cursor"]
    second = answer(rows, ReadRequest(kind="history", query="긴 대화", cursor=result["cursor"]))
    assert not {x["ref"] for x in result["items"]} & {x["ref"] for x in second["items"]}
    assert not answer(rows, ReadRequest(kind="decisions", query="사내 캠페인"))["items"]
    hit = answer(rows, ReadRequest(kind="history_range", query=rows[311].ref))
    assert len(hit["items"]) == 7 and hit["items"][3]["text"] == rows[311].text
    with pytest.raises(AppError):
        answer(rows, ReadRequest(kind="history_range", query="other"))


@pytest.mark.parametrize("query", ["노란색 구리", "노란색구리", "ｙｅｌｌｏｗ", "YELLOW"])
def test_match_near_the_end_stays_visible_in_authorized_surrounding_messages(query: str) -> None:
    body = "식물 실험 기록입니다. " * 230 + "노란색 구리 yellow"
    rows = [frame(0, "첫 질문"), frame(1, body), frame(2, "답변", "assistant")]
    (hit,) = answer(rows, ReadRequest(kind="history", query=query))["items"]
    assert "노란색 구리 yellow" in hit["text"] and len(hit["text"]) <= 512
    around = ReadRequest(kind="history_range", query=hit["ref"])
    nearby = answer(rows, around, focus=query)["items"]
    assert [item["message_id"] for item in nearby] == ["0", "1", "2"]
    assert nearby[1]["ref"] == hit["ref"] and nearby[1]["partial"] is True
    assert "노란색 구리 yellow" in nearby[1]["text"] and len(nearby[1]["text"]) <= 1024
    assert answer(rows, around)["items"][1]["text"] == body[:1024]
    with pytest.raises(AppError):
        answer([rows[0], rows[2]], around, focus=query)


def test_user_decisions_supersede_without_restoring_previous_value():
    rows = [
        frame(1, "결정: 주간 회의 = 오전 9시"),
        frame(2, "정정: 주간 회의 = 오전 10시"),
        frame(3, "결정: 주간 회의 = 오전 11시", "assistant"),
    ]
    request = ReadRequest(kind="decisions", query="주간회의")
    items = answer(rows, request)["items"]
    assert [i["text"] for i in items] == [rows[1].text]
    assert items[0]["revision"] == 2
    assert not answer(rows + [frame(4, "철회: 주간 회의")], request)["items"]
    assert not answer([rows[0], rows[2], frame(5, "철회: 주간 회의")], request)["items"]


def test_snapshot_only_includes_visible_root_branch():
    now = datetime.now(UTC)
    runs = [str(uuid4()) for _ in range(6)]
    snap = AgUiSnapshot.model_validate(
        {
            "thread_id": str(uuid4()),
            "active_tip_message_id": "4",
            "messages": [{"role": "user", "id": str(i), "content": str(i)} for i in range(6)],
            "message_links": [
                {
                    "message_id": str(i),
                    "parent_message_id": parent,
                    "physical_run_id": runs[i],
                    "created_at": now,
                }
                for i, parent in enumerate([None, "0", "0", "2", "3", "4"])
            ],
        }
    )
    assert [r.text for r in visible_chain(snap, set(runs) - {runs[3]})] == ["0", "2", "4"]
    snap.message_links[0].parent_message_id = "4"
    with pytest.raises(AppError):
        visible_chain(snap, set(runs))


async def test_index_never_reinstates_a_removed_correction_and_keeps_no_text(db):
    from sqlalchemy import select

    from app.models.moldy import MoldyDecision, MoldySearchItem
    from app.services.moldy_history import reconcile
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_moldy_admission import seed_main

    ctx = unit_context(TEST_USER_ID)
    main, _ = await seed_main(db)
    old = frame(0, "결정: 주간 회의 = 오전 9시")
    new = frame(1, "정정: 주간 회의 = 오전 10시")
    for _ in range(2):
        assert not await reconcile(db, ctx, main, [old, new], "policy")
        await db.commit()
    log = (await db.scalars(select(MoldyDecision).order_by(MoldyDecision.revision))).all()
    assert [r.status for r in log] == ["superseded", "current"]
    assert log[1].supersedes == log[0].id
    missing = await reconcile(db, ctx, main, [old], "policy")
    assert missing == {"주간회의"}
    assert not answer([old], ReadRequest(kind="decisions", query="주간 회의"), withdrawn=missing)[
        "items"
    ]
    assert log[1].status == "withdrawn"
    from app.services.moldy_history import retain_current_decisions

    fresh = frame(2, "결정: 주간 회의 = 오후 3시")
    assert await retain_current_decisions(db, ctx, [(main, 2)], [old]) == []
    assert await retain_current_decisions(db, ctx, [(main, 2)], [old, new, fresh]) == [fresh]
    assert (await db.scalars(select(MoldySearchItem.normalized_text))).one() != old.text
    assert "회의" not in log[1].topic


def test_withdrawn_decision_is_unavailable_even_through_neighbor_or_history():
    rows = [frame(0, "결정: 출발 = 10시"), frame(1, "다른 질문"), frame(2, "철회: 출발")]
    assert not answer(rows, ReadRequest(kind="history", query="10시"))["items"]
    assert len(answer(rows, ReadRequest(kind="history_range", query=rows[1].ref))["items"]) == 1
    assert not answer(rows[:2], ReadRequest(kind="history", query="10시"), withdrawn={"출발"})[
        "items"
    ]


def test_show_decision_at_requested_time_alongside_latest():
    from dataclasses import replace
    from datetime import timedelta

    first = frame(0, "결정: 출발 = 10시")
    assert first.time
    second = replace(frame(1, "정정: 출발 = 11시"), time=first.time + timedelta(days=1))
    result = answer([first, second], ReadRequest(kind="decisions", query="출발", as_of=first.time))
    assert [(i["revision"], i["current"]) for i in result["items"]] == [(2, True), (1, False)]


async def test_lookup_excludes_running_and_cross_owner_turns_and_rechecks_off(
    db, main_run, monkeypatch, client
):
    from uuid import UUID

    from app.feature_settings import CHAT_PAST_CONVERSATIONS, with_feature
    from app.models.conversation import Conversation
    from app.models.organization import Organization
    from app.schemas.moldy import MainContext
    from app.services import moldy_history
    from app.services.ag_ui_snapshot import conversation_output_policy
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
    from tests.conftest import TEST_USER_ID

    ctx = unit_context(TEST_USER_ID)
    cid = UUID(main_run["conversation_id"])
    conversation = await db.get_one(Conversation, cid)
    main = MainContext.model_validate(main_run["main"])
    org = await db.get_one(Organization, TEST_ORG_ID)
    policy = await conversation_output_policy(db, conversation, ctx)
    timestamp = datetime.now(UTC)
    calls = []

    async def snapshot(*args):
        calls.append(True)
        return AgUiSnapshot.model_validate(
            {
                "thread_id": str(cid),
                "output_policy_version": policy.version
                if policy and policy.mode != "off"
                else None,
                "active_tip_message_id": "other",
                "messages": [
                    {"role": "user", "id": "mine", "content": "결정: 행사 시각 = 오전 10시"},
                    {"role": "user", "id": "other", "content": "결정: 행사 시각 = 오전 11시"},
                ],
                "message_links": [
                    {
                        "message_id": "mine",
                        "created_at": timestamp,
                        "physical_run_id": main_run["typed_args"]["instruction_ref"],
                    },
                    {
                        "message_id": "other",
                        "parent_message_id": "mine",
                        "created_at": timestamp,
                        "physical_run_id": str(uuid4()),
                    },
                ],
            }
        )

    monkeypatch.setattr(moldy_history, "load_ag_ui_snapshot", snapshot)
    request = ReadRequest(kind="decisions", query="행사")
    result = await moldy_history.lookup(db, ctx, conversation, main, request)
    await db.commit()
    assert [r["message_id"] for r in result["items"]] == ["mine"]
    payload = {
        "conversation_id": str(cid),
        "main": main_run["main"],
        "kind": "history",
        "query": "행사",
    }
    url = "/api/moldy/history"
    page = await client.post(url, json=payload)
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    match = page.json()["items"]
    assert [r["message_id"] for r in match] == ["mine"]
    around = await client.post(
        url, json={**payload, "kind": "history_range", "query": match[0]["ref"]}
    )
    assert around.status_code == 200 and around.json()["items"] == match
    assert (await client.post(url, json={**payload, "focus": "행사"})).status_code == 422
    assert (
        await client.post(url, json={**payload, "conversation_id": str(uuid4())})
    ).status_code == 404
    assert (
        await client.post(url, json={**payload, "main": {**payload["main"], "context_revision": 7}})
    ).status_code == 409
    assert len(calls) == 3
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    await db.commit()
    with pytest.raises(AppError):
        await moldy_history.lookup(db, ctx, conversation, main, request)
    assert (await client.post(url, json=payload)).status_code == 404
    assert len(calls) == 3


async def test_derived_summary_is_idempotent_and_cannot_restore_late_or_missing_evidence(db):
    from sqlalchemy import select

    from app.agent_runtime.moldy_platform import Boundary
    from app.models.moldy import MoldySummary
    from app.services.moldy_history import boundary_summary, reconcile
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_moldy_admission import seed_main

    ctx = unit_context(TEST_USER_ID)
    main, _ = await seed_main(db)
    rows = [frame(i, f"토론 주제 {i}") for i in range(100)]
    ask = ReadRequest(kind="summary")

    async def invoke(boundary, items=rows, policy="p1"):
        await reconcile(db, ctx, main, items, policy)
        result = await boundary_summary(db, ctx, main, items, policy, boundary)
        await db.commit()
        return result

    for n in range(1, 11):
        boundary = Boundary(n * 10, tuple(f.mid for f in rows[n * 10 - 5 : n * 10]))
        for _ in range(2):
            assert (await invoke(boundary))["revision"] == 1
        summary = await invoke(ask)
        assert summary["through"] == n * 10 - 1
        assert [f["text"] for f in summary["items"]] == [f.text for f in rows[n * 10 - 5 : n * 10]]
    await invoke(Boundary(2, ("0", "1")))
    assert (await invoke(ask))["through"] == 99
    saved = (await db.scalars(select(MoldySummary))).all()
    assert len(saved) == 10
    assert sum(item.status == "ready" for item in saved) == 1
    assert "토론" not in str([item.payload for item in saved])
    assert not (await invoke(ask, rows[:-1]))["items"]
    assert not (await invoke(ask))["items"]
    assert (await invoke(Boundary(100, ("99",))))["revision"] == 2
    assert not (await invoke(ask, policy="p2"))["items"]


async def test_only_the_excerpt_that_a_question_recorded_last_is_found_again(db):
    from dataclasses import replace

    from sqlalchemy import select

    from app.agent_runtime.moldy_platform import Boundary
    from app.conversation_gate.policy import read_private_text_policy
    from app.feature_settings import CHAT_PAST_CONVERSATIONS, with_feature
    from app.models.moldy import MoldySummary
    from app.models.organization import Organization
    from app.services.moldy_history import boundary_summary, reconcile, recorded
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_moldy_admission import seed_main

    ctx = unit_context(TEST_USER_ID)
    main, _ = await seed_main(db)
    rows = [frame(i, f"토론 주제 {i}") for i in range(8)]
    policy = (await read_private_text_policy(db, ctx.tenant_id)).version
    older, latest = Boundary(2, ("0", "1")), Boundary(4, ("3", "1", "2"))

    async def found(boundary, *, user=ctx, chat=main.execution_conversation_id):
        return await recorded(db, user, chat, boundary)

    assert not await found(older)
    await reconcile(db, ctx, main, rows, policy)
    for boundary in (older, latest):
        await boundary_summary(db, ctx, main, rows, policy, boundary)
    await db.commit()
    assert await found(latest)
    assert not await found(older) and not await found(Boundary(4, ("1", "2", "3", "4")))
    assert not await found(latest, chat=uuid4())
    assert not await found(latest, user=replace(ctx, user_id=uuid4()))

    summary = (await db.scalars(select(MoldySummary).filter_by(status="ready"))).one()
    summary.policy_version = "another"
    await db.commit()
    assert not await found(latest)
    summary.policy_version = policy
    main.context_revision += 1
    await db.commit()
    assert not await found(latest)
    main.context_revision -= 1
    await db.commit()
    assert await found(latest)
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    await db.commit()
    with pytest.raises(AppError):
        await found(latest)


@pytest.mark.parametrize("count", [11, 50, 100, 101])
def test_timeline_page_order_after_interruption(count):
    rows = [frame(i, f"보관한 근거 {i}") for i in range(count)]
    req = ReadRequest(kind="history")
    actual = []
    while True:
        page = answer(rows, req, timeline=True)
        assert 1 <= len(page["items"]) <= 10
        actual.extend(row["ref"] for row in page["items"])
        if not page["cursor"]:
            break
        req = ReadRequest(kind="history", cursor=page["cursor"])
        with pytest.raises(AppError):
            answer(rows[1:], req, timeline=True)
    assert actual == [row.ref for row in reversed(rows)]
    assert not answer(rows, ReadRequest(kind="history"))["items"]
