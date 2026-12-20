"""Trace storage — persist SSE event sequences per assistant turn.

W5 Phase 1: end-of-turn batch persistence. Events accumulate in a list during
``stream_agent_response`` and are flushed once when the stream completes (or
fails). Sufficient for W6 shared-page rendering.

W3-out M2: partial flush — ``append_events`` UPSERT은 stream 진행 중 32 events
또는 2초마다 호출되어 ``status='streaming'`` row를 점진적으로 채운다.
``finalize_turn`` 은 message_end / 정상 종료 / 실패 분기에서 한 번 호출되어
``status`` 를 종결 상태로 갱신하고 ``linked_message_ids`` 를 부착한다.
기존 ``record_turn`` 은 [DEPRECATED] backward-compat shim — 신규 호출 경로는
``append_events`` + ``finalize_turn`` 조합을 사용한다 (W3-out M6 retrospective).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    Insert,
    Text,
    and_,
    bindparam,
    cast,
    func,
    insert,
    lambda_stmt,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import Insert as PgInsert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import Insert as SqliteInsert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.agent_runtime.journal_continuity import JOURNAL_GAP_BEFORE
from app.agent_runtime.message_utils import parse_msg_id
from app.authz.org_context import OrgContext
from app.database import is_postgres
from app.guardrails.detectors import mask_secret_spans
from app.jobs import wake
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.message_event import MessageEvent, MessageEventChunk

TraceStatus = Literal["streaming", "completed", "failed"]

logger = logging.getLogger(__name__)


def _mask_event_body(value: Any) -> Any:
    if isinstance(value, str):
        return mask_secret_spans(value)
    if isinstance(value, list):
        return [_mask_event_body(item) for item in value]
    if isinstance(value, dict):
        return {key: _mask_event_body(item) for key, item in value.items()}
    return value


def _stored_event(event: dict[str, Any]) -> dict[str, Any]:
    stored = {key: value for key, value in event.items() if key != JOURNAL_GAP_BEFORE}
    if "data" in stored:
        stored["data"] = _mask_event_body(stored["data"])
    params = stored.get("params")
    if isinstance(params, dict) and "data" in params:
        stored["params"] = {**params, "data": _mask_event_body(params["data"])}
    return stored


def _extract_msg_id(events: list[dict[str, Any]]) -> str | None:
    """``message_start`` 이벤트의 ``data.id``를 assistant message id로 사용.

    스트림 직후 graph 에러로 ``message_start``가 안 발행된 비정상 케이스에서는
    ``None``을 돌려 caller가 새 UUID를 할당하게 한다.
    """
    for evt in events:
        if evt.get("event") == "message_start":
            data = evt.get("data") or {}
            value = data.get("id")
            if isinstance(value, str) and value:
                return value
    return None


def _resolve_linked_ids(
    conversation_id: uuid.UUID, raw_msg_ids: list[str] | None
) -> list[str] | None:
    if not raw_msg_ids:
        return None
    return [str(parse_msg_id(raw, conversation_id, idx)) for idx, raw in enumerate(raw_msg_ids)]


def _turn_chunks(record: MessageEvent | type[MessageEvent]) -> ColumnElement[bool]:
    return and_(
        MessageEventChunk.message_event_id == record.id,
        MessageEventChunk.conversation_id == record.conversation_id,
        MessageEventChunk.assistant_msg_id == record.assistant_msg_id,
    )


def _upsert_trace_parent(parent: PgInsert | SqliteInsert) -> Insert:
    insert_row = parent.values(
        conversation_id=bindparam("conversation"),
        assistant_msg_id=bindparam("message"),
        status=bindparam("trace_status"),
        last_event_id=bindparam("cursor"),
        events=[],
    )
    return insert_row.on_conflict_do_update(
        index_elements=[MessageEvent.assistant_msg_id],
        where=MessageEvent.conversation_id == insert_row.excluded.conversation_id,
        set_={
            "status": insert_row.excluded.status,
            "last_event_id": func.coalesce(
                insert_row.excluded.last_event_id, MessageEvent.last_event_id
            ),
            "updated_at": insert_row.excluded.updated_at,
        },
    ).returning(MessageEvent)


_PG_TRACE_PARENT = lambda_stmt(
    lambda: select(MessageEvent).from_statement(_upsert_trace_parent(pg_insert(MessageEvent)))
)
_SQLITE_TRACE_PARENT = lambda_stmt(
    lambda: select(MessageEvent).from_statement(_upsert_trace_parent(sqlite_insert(MessageEvent)))
)


def _chunk_insert() -> Insert:
    turn_id = bindparam("turn_id")
    room = bindparam("room")
    message = bindparam("message")
    prefix = bindparam("prefix")
    last = (
        select(MessageEventChunk.seq_end)
        .where(
            MessageEventChunk.message_event_id == turn_id,
            MessageEventChunk.conversation_id == room,
            MessageEventChunk.assistant_msg_id == message,
            MessageEventChunk.seq_end > prefix,
        )
        .order_by(MessageEventChunk.seq_start.desc())
        .limit(1)
        .scalar_subquery()
    )
    start = func.coalesce(last, prefix) + bindparam("offset")
    return insert(MessageEventChunk).values(
        message_event_id=turn_id,
        conversation_id=room,
        assistant_msg_id=message,
        seq_start=start,
        seq_end=start + bindparam("span"),
        first_event_id=bindparam("first"),
        last_event_id=bindparam("last"),
        event_ids=bindparam("ids"),
        events=bindparam("payload"),
    )


_INSERT_CHUNK = _chunk_insert()
_PG_INSERT_CHUNK = _INSERT_CHUNK.returning(
    func.pg_notify(wake.CHANNEL, cast(MessageEventChunk.conversation_id, Text))
)


async def lock_event_parent(db: AsyncSession, conversation_id: uuid.UUID) -> None:
    """Take the FK lock before the run lock, as required by child authorization.

    Both streaming chunks and the final event can need this key-share lock.
    Taking it only inside append_events inverts the order with a child panel read.
    """
    await db.scalar(
        select(Conversation.id)
        .where(Conversation.id == conversation_id)
        .with_for_update(read=True, key_share=True)
    )


async def append_events(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    assistant_msg_id: str,
    events_chunk: list[dict[str, Any]],
    status: TraceStatus = "streaming",
    known_event_ids: set[str] | None = None,
) -> MessageEvent | None:
    """Partial flush — append event payload into chunk rows for the turn.

    W3-out M2의 핵심 hot path. ``stream_agent_response`` 의 emit 클로저가
    32 events 또는 2초마다 호출. dedup-by-id로 boundary 중복(같은 chunk가
    재시도 등으로 두 번 도달)을 방지한다.

    Behavior:
    - row가 없으면 INSERT. Parent ``events`` 는 legacy 호환용으로 비워둔다.
    - row가 있으면 payload는 ``message_event_chunks`` 에 append-only insert.
    - ``last_event_id`` tracks the last newly stored ID. Replayed input cannot rewind it.
    - ``status`` 는 caller가 명시. 기본 'streaming'.
    - ``updated_at`` 은 model의 ``onupdate=now()`` 가 자동 갱신
      (INSERT 시도 server_default 적용).
    - ``known_event_ids`` (BE-P5(d)): caller 가 유지하는 run-scoped persisted
      event id 셋. 주어지면 flush 마다 누적 chunk 전체를 재 SELECT 하던
      O(T²/64) 재로드를 건너뛴다. **DB 상태와 일치해야 한다** — caller 는
      commit 성공분만 셋에 반영하고, 실패 시 다음 flush 를 재로드 경로(None)
      로 보내야 유실이 없다 (:func:`load_persisted_event_ids` 로 시드).

    Caller commits the session.

    Returns:
        Updated/inserted MessageEvent row, or ``None`` if ``events_chunk`` 가 비었음.
    """
    if not events_chunk:
        return None

    new_events = _dedupe_events(events_chunk, known_event_ids)
    event_ids = _event_ids(new_events)
    postgres = is_postgres(db)
    row = await db.scalars(
        _PG_TRACE_PARENT if postgres else _SQLITE_TRACE_PARENT,
        {
            "conversation": conversation_id,
            "message": assistant_msg_id,
            "trace_status": status,
            "cursor": event_ids[-1] if known_event_ids is not None and event_ids else None,
        },
        execution_options={"populate_existing": True},
    )
    record = row.one()
    if known_event_ids is None:
        new_events = _dedupe_events(new_events, await _load_existing_event_ids(db, record))
        event_ids = _event_ids(new_events)
        if event_ids:
            record.last_event_id = event_ids[-1]

    if new_events:
        await db.execute(
            _PG_INSERT_CHUNK if postgres else _INSERT_CHUNK,
            {
                "turn_id": record.id,
                "room": conversation_id,
                "message": assistant_msg_id,
                "prefix": len(record.events or []),
                "offset": 2
                if any(evt.get(JOURNAL_GAP_BEFORE) is True for evt in new_events)
                else 1,
                "span": len(new_events) - 1,
                "first": event_ids[0] if event_ids else None,
                "last": event_ids[-1] if event_ids else None,
                "ids": event_ids,
                "payload": [_stored_event(evt) for evt in new_events],
            },
        )
        if not postgres:
            await wake.announce(db, conversation_id)
    return record


async def load_persisted_event_ids(db: AsyncSession, *, assistant_msg_id: str) -> set[str]:
    """BE-P5(d) 시드 — run 의 기존 persisted event id 전체를 1회 로드.

    ``build_persist_callback`` 이 첫 flush 에서 캐시를 시드할 때 쓴다. row 가
    아직 없으면(신규 run) 빈 셋. row 가 이미 있으면(같은 run_id 재개 등)
    legacy ``events`` + 모든 chunk 의 id 를 합쳐 정확한 dedup 기준을 준다.
    """

    existing = await db.execute(
        select(MessageEvent).where(MessageEvent.assistant_msg_id == assistant_msg_id)
    )
    record = existing.scalar_one_or_none()
    if record is None:
        return set()
    return await _load_existing_event_ids(db, record)


async def _load_existing_event_ids(db: AsyncSession, record: MessageEvent) -> set[str]:
    ids: set[str] = {
        evt.get("id")  # type: ignore[misc]
        for evt in (record.events or [])
        if isinstance(evt.get("id"), str)
    }
    result = await db.execute(
        select(MessageEventChunk.event_ids)
        .where(_turn_chunks(record))
        .order_by(MessageEventChunk.seq_start)
    )
    for chunk_ids in result.scalars().all():
        ids.update(str(event_id) for event_id in (chunk_ids or []) if event_id)
    return ids


def _event_ids(events: list[dict[str, Any]]) -> list[str]:
    return [eid for event in events if isinstance(eid := event.get("id"), str) and eid]


def _dedupe_events(
    events: list[dict[str, Any]], persisted: set[str] | None = None
) -> list[dict[str, Any]]:
    seen: set[str] = set()
    merged: list[dict[str, Any]] = []
    for event in events:
        event_id = event.get("id")
        if isinstance(event_id, str) and event_id:
            if event_id in seen or (persisted is not None and event_id in persisted):
                continue
            seen.add(event_id)
        merged.append(event)
    return merged


async def load_events(db: AsyncSession, record: MessageEvent) -> list[dict[str, Any]]:
    """Return legacy row events plus append-only chunk events, deduped by id."""

    events: list[dict[str, Any]] = list(record.events or [])
    result = await db.execute(
        select(MessageEventChunk.events)
        .where(_turn_chunks(record))
        .order_by(MessageEventChunk.seq_start, MessageEventChunk.created_at)
    )
    for chunk_events in result.scalars().all():
        events.extend(chunk_events or [])
    return _dedupe_events(events)


async def load_events_many(
    db: AsyncSession, records: Sequence[MessageEvent]
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Batch variant of :func:`load_events` — one IN query for every record.

    The poll-path interrupt hydration previously called ``load_events`` per
    MessageEvent row (BE-P1: 1+N queries per GET /messages on long
    conversations). The global (seq_start, created_at) ordering preserves each
    record's own chunk order, so per-record extend matches the single-record
    path exactly.
    """

    by_record: dict[uuid.UUID, list[dict[str, Any]]] = {
        record.id: list(record.events or []) for record in records
    }
    if not by_record:
        return {}
    result = await db.execute(
        select(MessageEventChunk.message_event_id, MessageEventChunk.events)
        .join(MessageEvent, _turn_chunks(MessageEvent))
        .where(MessageEventChunk.message_event_id.in_(by_record.keys()))
        .order_by(MessageEventChunk.seq_start, MessageEventChunk.created_at)
    )
    for message_event_id, chunk_events in result.all():
        bucket = by_record.get(message_event_id)
        if bucket is not None:
            bucket.extend(chunk_events or [])
    return {record_id: _dedupe_events(events) for record_id, events in by_record.items()}


async def finalize_turn(
    db: AsyncSession,
    *,
    assistant_msg_id: str,
    status: TraceStatus = "completed",
    raw_msg_ids: list[str] | None = None,
    conversation_id: uuid.UUID | None = None,
    external_trace_provider: str | None = None,
    external_trace_id: str | None = None,
    external_trace_url: str | None = None,
) -> MessageEvent | None:
    """Mark a streaming turn as finished and attach linked message ids.

    W3-out M2 — ``_persist_trace`` 의 final-write 책임을 흡수. 정상 종료
    (message_end), 예외, GraphInterrupt 모두 finally 블록에서 호출.

    Behavior:
    - row 없음 → ``None`` 반환 (events 0건이라 append_events가 한 번도 안
      불린 비정상 케이스. caller가 record_turn fallback 결정).
    - row 있음 → status, completed_at, updated_at 갱신. raw_msg_ids 제공 시
      linked_message_ids 갱신 (NULL 덮어쓰기 OK).

    ``conversation_id`` 는 raw_msg_ids → linked_ids 변환에만 필요. 이미 row
    가 있으면 row의 conversation_id를 사용해 caller가 생략 가능.

    Caller commits the session.
    """
    changes: dict[str, Any] = {
        "status": status,
        "completed_at": datetime.now(UTC).replace(tzinfo=None),
    }
    if raw_msg_ids:
        if conversation_id is None:
            conversation_id = await db.scalar(
                select(MessageEvent.conversation_id).where(
                    MessageEvent.assistant_msg_id == assistant_msg_id
                )
            )
            if conversation_id is None:
                return None
        changes["linked_message_ids"] = _resolve_linked_ids(conversation_id, raw_msg_ids)
    if external_trace_provider or external_trace_id or external_trace_url:
        changes.update(
            external_trace_provider=external_trace_provider,
            external_trace_id=external_trace_id,
            external_trace_url=external_trace_url,
        )
    record = await db.scalar(
        update(MessageEvent)
        .where(MessageEvent.assistant_msg_id == assistant_msg_id)
        .values(**changes)
        .returning(MessageEvent),
        execution_options={"populate_existing": True, "synchronize_session": False},
    )
    if record is not None:
        await wake.announce(db, record.conversation_id)
    return record


async def record_turn(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    events: list[dict[str, Any]],
    raw_msg_ids: list[str] | None = None,
    status: TraceStatus = "completed",
    external_trace_provider: str | None = None,
    external_trace_id: str | None = None,
    external_trace_url: str | None = None,
) -> MessageEvent | None:
    """[DEPRECATED — 신규 호출자 추가 금지] one-shot turn persistence shim.

    W3-out 트랙 종료 (M6) 시점 기준 production 호출자는 단 1곳:
    ``routers/conversations._finalize_trace`` 의 fallback path (``finalize_turn``
    이 row 를 못 찾고 + ``trace_sink`` 에 events 가 모인 비정상 종료 케이스).
    나머지 호출자는 모두 테스트 (``test_trace_storage.py`` 12건 + ``test_shares_
    router.py`` 시드).

    **신규 코드는 반드시** ``append_events`` (partial flush) + ``finalize_turn``
    조합을 사용. ``record_turn`` 추가 호출은 invariant (``IntegrityError`` 보장
    vs ``append_events`` UPSERT) 가 분산되어 디버깅을 어렵게 한다.

    제거 절차 (별도 PR):
    1. ``finalize_turn`` 에 ``events_fallback: list | None = None`` 옵션 추가
       — 호출자가 row 부재 시 events 로 새 row insert + IntegrityError invariant
       유지하는 분기 흡수.
    2. production 호출자 1곳을 ``finalize_turn(events_fallback=trace_sink)`` 로
       마이그레이션.
    3. test_trace_storage.py 12건을 ``finalize_turn(events_fallback=...)`` 또는
       ``append_events`` 패턴으로 이전.
    4. ``record_turn`` 삭제.

    --- 기존 contract (현 호출자가 의존) ---
    No-op when ``events`` is empty (interrupt before message_start, etc.).
    Caller commits the session.

    ``raw_msg_ids`` (W6 정확도): 이 turn 동안 노출된 langchain 메시지 raw id
    목록 (중복 제거됨, streaming 순서 보존). ``parse_msg_id``로 UUID 변환 후
    ``linked_message_ids`` 컬럼에 저장. None이면 컬럼은 NULL.
    """
    if not events:
        return None

    msg_id = _extract_msg_id(events) or str(uuid.uuid4())
    last_event_id = events[-1].get("id")
    last_id = last_event_id if isinstance(last_event_id, str) and last_event_id else None

    linked_ids = _resolve_linked_ids(conversation_id, raw_msg_ids)

    now = datetime.now(UTC).replace(tzinfo=None)
    record = MessageEvent(
        conversation_id=conversation_id,
        assistant_msg_id=msg_id,
        events=[_stored_event(evt) for evt in events],
        last_event_id=last_id,
        linked_message_ids=linked_ids,
        external_trace_provider=external_trace_provider,
        external_trace_id=external_trace_id,
        external_trace_url=external_trace_url,
        status=status,
        completed_at=now,
        updated_at=now,
    )
    db.add(record)
    return record


async def independent_trace_ids(
    db: AsyncSession, conversation_id: uuid.UUID, trace_ids: Collection[str], context: OrgContext
) -> set[str]:
    """The managed worker persists each turn under the canonical UUID of its run."""
    from app.services.independent_job_runs import readable_independent_child_run_ids

    candidates: set[uuid.UUID] = set()
    for trace_id in trace_ids:
        try:
            run_id = uuid.UUID(trace_id)
        except ValueError:
            continue
        if str(run_id) == trace_id:
            candidates.add(run_id)
    visible = await readable_independent_child_run_ids(
        db, conversation_id=conversation_id, run_ids=candidates, context=context
    )
    return {str(run_id) for run_id in visible}


async def get_readable_conversation_traces(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> list[MessageEvent]:
    if conversation.source != INDEPENDENT_JOB_SOURCE:
        from app.services.returned_turns import withdrawn_result_runs

        records = await get_traces_for_conversation(db, conversation.id)
        denied = await withdrawn_result_runs(db, context, conversation.id)
        if not denied:
            return records
        from app.authz.conversation_run_scope import private_run_predicate
        from app.models.conversation_run import ConversationRun

        readable = await db.scalars(
            select(ConversationRun.id).where(
                private_run_predicate(context),
                ConversationRun.conversation_id == conversation.id,
                ConversationRun.id.not_in(denied),
            )
        )
        proven = {uid.hex for uid in readable}
        return [
            record
            for record in records
            if record.assistant_msg_id.replace("-", "").lower() in proven
        ]
    trace_ids = await db.scalars(
        select(MessageEvent.assistant_msg_id).where(MessageEvent.conversation_id == conversation.id)
    )
    visible = await independent_trace_ids(db, conversation.id, trace_ids.all(), context)
    if not visible:
        return []
    return await get_traces_for_conversation(db, conversation.id, trace_ids=visible)


async def get_traces_for_conversation(
    db: AsyncSession, conversation_id: uuid.UUID, *, trace_ids: Collection[str] | None = None
) -> list[MessageEvent]:
    """Return turn traces for a conversation, oldest-first."""
    query = select(MessageEvent).where(MessageEvent.conversation_id == conversation_id)
    if trace_ids is not None:
        query = query.where(MessageEvent.assistant_msg_id.in_(trace_ids))
    result = await db.execute(query.order_by(MessageEvent.created_at))
    records = list(result.scalars().all())
    for record in records:
        set_committed_value(record, "events", await load_events(db, record))
    return records


async def get_trace_by_msg_id(db: AsyncSession, assistant_msg_id: str) -> MessageEvent | None:
    """Lookup a single turn trace by its assistant message id."""
    result = await db.execute(
        select(MessageEvent).where(MessageEvent.assistant_msg_id == assistant_msg_id)
    )
    record = result.scalar_one_or_none()
    if record is not None:
        set_committed_value(record, "events", await load_events(db, record))
    return record
