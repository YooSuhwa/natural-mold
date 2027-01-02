"""Current-branch evidence from the same authorized projection as chat history."""

import re
from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_platform import Boundary, ReadRequest
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.conversation_scope import require_private_conversation
from app.authz.moldy_lineage import predecessors
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy, read_private_text_policy
from app.error_codes import conversation_not_found
from app.feature_settings import user_history_permitted as allowed
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyContext, MoldyDecision, MoldySearchItem, MoldySummary
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.schemas.moldy import MainContext
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.ag_ui_snapshot import load_ag_ui_snapshot, require_snapshot_policy
from app.services.moldy_candidates import normalized
from app.services.moldy_context import resolve_main_target, stale_context
from app.services.moldy_sessions import owner


def excerpt_start(text: str, query: str, limit: int) -> int:
    if not query or len(text) <= limit:
        return 0
    position = text.find(query)
    if position < 0:
        needle = normalized(query)
        if not needle or (normalized_position := normalized(text).find(needle)) < 0:
            return 0
        position = (
            bisect_right(
                range(len(text) + 1), normalized_position, key=lambda n: len(normalized(text[:n]))
            )
            - 1
        )
    return max(0, min(position - 80, len(text) - limit))


@dataclass(frozen=True)
class Frame:
    seq: int
    mid: str
    role: str
    text: str
    time: datetime | None
    run: str

    @property
    def ref(self) -> str:
        return ag_ui_request_digest([self.run, self.mid, self.seq, self.text])[:32]

    def public(self, query: str, limit: int = 512) -> dict:
        start = excerpt_start(self.text, query, limit)
        return {
            "ref": self.ref,
            "role": self.role,
            "seq": self.seq,
            "at": self.time.isoformat() if self.time else None,
            "message_id": self.mid,
            "text": self.text[start : start + limit],
            "partial": bool(start or len(self.text) > limit),
        }


def visible_chain(
    snap: AgUiSnapshot, permitted: set[str], *, questions: frozenset[str] = frozenset()
) -> list[Frame]:
    links = {link.message_id: link for link in snap.message_links if not link.subagent_run_id}
    messages = {m.id: m for m in snap.messages if m.role != "activity"}
    order = []
    seen: set[str] = set()
    mid = snap.active_tip_message_id
    while mid:
        if mid in seen or mid not in links or mid not in messages:
            raise stale_context()
        seen.add(mid)
        order.append(mid)
        mid = links[mid].parent_message_id
    rows = []
    for seq, key in enumerate(reversed(order)):
        link = links[key]
        msg = messages[key]
        if (
            msg.role not in ("user", "assistant")
            or getattr(msg, "name", None)
            or not isinstance(msg.content, str)
            or not msg.content.strip()
            or link.unconfirmed_effect
            or link.quota_stop
            or not link.physical_run_id
            or (
                link.physical_run_id not in permitted
                and not (msg.role == "user" and link.physical_run_id in questions)
            )
        ):
            continue
        if msg.role == "assistant" and msg.tool_calls:
            continue
        rows.append(Frame(seq, key, msg.role, msg.content, link.created_at, link.physical_run_id))
    return rows


def decision(row: Frame) -> tuple[str, bool] | None:
    if row.role != "user":
        return None
    match = re.fullmatch(
        r"(?i)(결정|정정|decision|correction)\s*[:：]\s*([^=\n]{1,100})\s*=\s*(\S[^\n]{0,500})",
        row.text.strip(),
    )
    if match and (topic := normalized(match[2])):
        return topic, False
    remove = re.fullmatch(r"(?i)(철회|withdraw)\s*[:：]\s*([^=\n]{1,100})", row.text.strip())
    if remove and (topic := normalized(remove[2])):
        return topic, True
    return None


def answer(
    rows: list[Frame],
    request: ReadRequest,
    *,
    withdrawn: set[str] | None = None,
    timeline: bool = False,
    focus: str = "",
) -> dict:
    versions: dict[str, int] = {}
    changes: dict[str, list[tuple[int, Frame]]] = {}
    revoked: dict[str, int] = {}
    for row in rows:
        if entry := decision(row):
            topic, remove = entry
            versions[topic] = versions.get(topic, 0) + 1
            if remove:
                changes.pop(topic, None)
                revoked[topic] = row.seq
            else:
                changes.setdefault(topic, []).append((versions[topic], row))

    def visible(row: Frame) -> bool:
        if not (entry := decision(row)):
            return True
        topic = entry[0]
        return topic not in (withdrawn or set()) and row.seq > revoked.get(topic, -1)

    def in_period(row: Frame) -> bool:
        return (not request.since or bool(row.time and row.time >= request.since)) and (
            not request.as_of or bool(row.time and row.time <= request.as_of)
        )

    rows = [row for row in rows if visible(row)]
    if request.kind == "history_range":
        index = next((i for i, row in enumerate(rows) if row.ref == request.query), None)
        if index is None:
            raise conversation_not_found()
        return {
            "items": [
                row.public(focus if row is rows[index] else "", 1024)
                for row in rows[max(index - 3, 0) : index + 4]
            ]
        }
    query = normalized(request.query)
    if not query and not timeline:
        return {"items": []}
    if request.kind == "decisions":
        items = []
        for topic, history in changes.items():
            latest = history[-1]
            if not visible(latest[1]):
                continue
            then = next((pair for pair in reversed(history) if in_period(pair[1])), None)
            if not then or not (query in topic or query in normalized(then[1].text)):
                continue
            for version, row in [latest] if then == latest else [latest, then]:
                items.append(
                    {
                        **row.public(request.query, 640),
                        "revision": version,
                        "current": row == latest[1],
                    }
                )
        return {"items": sorted(items, key=lambda x: x["seq"], reverse=True)[:5]}
    hits = [row for row in reversed(rows) if in_period(row) and query in normalized(row.text)]
    boundary = ag_ui_request_digest([query, [r.ref for r in hits]])
    offset = 0
    if request.cursor:
        stamp, _, position = request.cursor.partition(".")
        if (
            stamp != boundary
            or not position.isascii()
            or not position.isdecimal()
            or int(position) >= len(hits)
            or int(position) % 10
        ):
            raise stale_context()
        offset = int(position)
    return {
        "items": [row.public(request.query) for row in hits[offset : offset + 10]],
        "cursor": f"{boundary}.{offset + 10}" if offset + 10 < len(hits) else None,
    }


async def retain_current_decisions(
    db: AsyncSession, ctx: OrgContext, retired: list[tuple[MoldyContext, int]], rows: list[Frame]
) -> list[Frame]:
    if not retired:
        return rows
    events = {frame.mid: entry[0] for frame in rows if (entry := decision(frame))}
    if not events:
        return rows
    records = await db.scalars(
        select(MoldyDecision)
        .where(
            private_scope_predicate(MoldyDecision, ctx),
            MoldyDecision.context_id.in_([target.id for target, _ in retired]),
        )
        .order_by(MoldyDecision.revision)
    )
    latest = {(record.context_id, record.topic): record for record in records}
    hidden: dict[str, int] = {}
    for topic in set(events.values()):
        for target, end in retired:
            fingerprint = ag_ui_request_digest([str(target.id), target.context_revision, topic])
            last = latest.get((target.id, fingerprint))
            if last and (last.status != "current" or events.get(last.source_message_id) != topic):
                hidden[topic] = end
    return [frame for frame in rows if frame.seq >= hidden.get(events.get(frame.mid, ""), 0)]


async def reconcile(
    db: AsyncSession, ctx: OrgContext, target: MoldyContext, rows: list[Frame], policy: str
) -> set[str]:
    """Keep only reference fingerprints and withdrawal tombstones outside the live projection."""
    locked = await db.scalar(
        select(MoldyContext.id)
        .where(
            private_scope_predicate(MoldyContext, ctx),
            MoldyContext.id == target.id,
            MoldyContext.active.is_(True),
            MoldyContext.context_revision == target.context_revision,
        )
        .with_for_update()
    )
    if not locked:
        raise stale_context()
    indexed = (
        await db.scalars(
            select(MoldySearchItem).where(
                private_scope_predicate(MoldySearchItem, ctx),
                MoldySearchItem.context_id == target.id,
                MoldySearchItem.source_type == "main.message",
            )
        )
    ).all()
    keys = {i.source_id: i for i in indexed}
    now = datetime.now(UTC)
    topic_rows: dict[str, list[tuple[Frame, bool]]] = {}
    for frame in rows:
        item = keys.pop(frame.mid, None)
        if not item:
            item = MoldySearchItem(
                **owner(ctx),
                context_id=target.id,
                source_type="main.message",
                source_id=frame.mid,
                version=target.context_revision,
            )
            db.add(item)
        if item.parent_ref != frame.ref:
            item.seq = frame.seq
            item.parent_ref = frame.ref
            item.normalized_text = ag_ui_request_digest([policy, normalized(frame.text)])
            item.indexed_at = now
        if (event := decision(frame)) and frame.time:
            topic_rows.setdefault(event[0], []).append((frame, event[1]))
    for missing in keys.values():
        await db.delete(missing)
    existing = (
        await db.scalars(
            select(MoldyDecision)
            .where(
                private_scope_predicate(MoldyDecision, ctx), MoldyDecision.context_id == target.id
            )
            .order_by(MoldyDecision.revision)
        )
    ).all()
    latest = {item.decision_id: item for item in existing}
    known = {(item.decision_id, item.source_message_id) for item in existing}
    permitted = {f.mid for f in rows}
    for item in existing:
        if item.source_message_id not in permitted:
            item.status = "withdrawn"
    withdrawn = set()
    for topic, events in topic_rows.items():
        fingerprint = ag_ui_request_digest([str(target.id), target.context_revision, topic])
        did = uuid5(target.id, fingerprint)
        previous = latest.get(did)
        for frame, revoked in events:
            if (did, frame.mid) in known:
                continue
            if previous and previous.status == "current":
                previous.status = "superseded"
                await db.flush()
            current = MoldyDecision(
                **owner(ctx),
                context_id=target.id,
                decision_id=did,
                revision=previous.revision + 1 if previous else 1,
                topic=fingerprint,
                source_message_id=frame.mid,
                effective_at=frame.time,
                supersedes=previous.id if previous else None,
                status="withdrawn" if revoked else "current",
            )
            db.add(current)
            await db.flush()
            previous = current
        if previous and (
            previous.status != "current" or previous.source_message_id != events[-1][0].mid
        ):
            withdrawn.add(topic)
    ready = await db.scalar(
        select(MoldySummary).where(
            private_scope_predicate(MoldySummary, ctx),
            MoldySummary.context_id == target.id,
            MoldySummary.status == "ready",
        )
    )
    if ready and (
        ready.policy_version != policy or not set(ready.source_refs).issubset({f.ref for f in rows})
    ):
        ready.status = "invalid"
    await db.flush()
    return withdrawn


async def boundary_summary(
    db: AsyncSession,
    ctx: OrgContext,
    target: MoldyContext,
    rows: list[Frame],
    policy: str,
    request: Boundary | ReadRequest,
) -> dict:
    scope = (
        private_scope_predicate(MoldySummary, ctx),
        MoldySummary.context_id == target.id,
    )
    current = await db.scalar(select(MoldySummary).where(*scope, MoldySummary.status == "ready"))
    if isinstance(request, Boundary):
        selected = {key for key in request.topics if key}
        evidence = [f for f in rows if f.mid in selected and f.role == "user" and not decision(f)]
        if not evidence or len(evidence) != len(selected):
            return {"items": []}
        through = evidence[-1].seq
        refs = [f.ref for f in evidence]
        if current and current.through_seq > through:
            return {"items": []}
        record = await db.scalar(
            select(MoldySummary).where(
                *scope, MoldySummary.through_seq == through, MoldySummary.policy_version == policy
            )
        )
        if record and current is record and record.source_refs == refs:
            return {"items": [], "revision": record.revision}
        if current:
            current.status = "invalid"
            await db.flush()
        if not record:
            record = MoldySummary(
                **owner(ctx),
                context_id=target.id,
                from_seq=evidence[0].seq,
                through_seq=through,
                policy_version=policy,
                revision=1,
            )
            db.add(record)
        else:
            record.revision += 1
            record.from_seq = evidence[0].seq
        record.payload = {
            "version": target.context_revision,
            "topic_refs": refs,
            "cutoff": request.cutoff,
        }
        record.source_refs = refs
        record.status = "pending"
        await db.flush()
        record.status = "ready"
        await db.flush()
        return {"items": [], "revision": record.revision}
    if not current or current.payload.get("version") != target.context_revision:
        return {"items": []}
    items = [
        f.public("", 160)
        for f in rows
        if f.ref in current.source_refs and f.role == "user" and not decision(f)
    ]
    if len(items) != len(current.source_refs):
        current.status = "invalid"
        return {"items": []}
    return {"items": items, "through": current.through_seq, "revision": current.revision}


async def _readable_policy(db: AsyncSession, ctx: OrgContext) -> GatePolicy:
    if not await allowed(db, ctx):
        raise conversation_not_found()
    try:
        policy = await read_private_text_policy(db, ctx.tenant_id)
    except GateRejected as exc:
        if exc.reason == GateReason.ROLLOUT_PAUSED:
            raise conversation_not_found() from exc
        raise
    if policy.mode != "off" and not settings.conversation_gate_web_enabled:
        raise conversation_not_found()
    return policy


async def recorded(
    db: AsyncSession, ctx: OrgContext, conversation_id: UUID, boundary: Boundary
) -> bool:
    """Whether a question of this chat already recorded an excerpt of the same messages."""
    policy = await _readable_policy(db, ctx)
    summary = await db.scalar(
        select(MoldySummary)
        .join(MoldyContext, MoldyContext.id == MoldySummary.context_id)
        .where(
            private_scope_predicate(MoldySummary, ctx),
            private_scope_predicate(MoldyContext, ctx),
            MoldyContext.execution_conversation_id == conversation_id,
            MoldyContext.active.is_(True),
            MoldySummary.payload["version"].as_integer() == MoldyContext.context_revision,
            MoldySummary.policy_version == policy.version,
            MoldySummary.status == "ready",
        )
    )
    if summary is None:
        return False
    kept = await db.scalars(
        select(MoldySearchItem.source_id).where(
            private_scope_predicate(MoldySearchItem, ctx),
            MoldySearchItem.context_id == summary.context_id,
            MoldySearchItem.source_type == "main.message",
            MoldySearchItem.parent_ref.in_(summary.source_refs),
        )
    )
    return set(kept) == {key for key in boundary.topics if key}


async def lookup(
    db: AsyncSession,
    ctx: OrgContext,
    conversation: Conversation,
    main: MainContext,
    request: ReadRequest | Boundary,
    *,
    timeline: bool = False,
    focus: str = "",
) -> dict:
    policy = await _readable_policy(db, ctx)
    from app.services.returned_turns import returned_turns

    target = await resolve_main_target(db, ctx, conversation.id, main)
    if target is None:
        raise conversation_not_found()
    prior = list(await db.scalars(predecessors(ctx, conversation.id)))
    sources = []
    for ancestor in prior:
        old = await require_private_conversation(db, ancestor.execution_conversation_id, ctx)
        if (
            old.agent_id != conversation.agent_id
            or old.active_branch_checkpoint_id != ancestor.checkpoint_id
        ):
            raise stale_context()
        sources.append((old, ancestor.checkpoint_id))
    sources.append((conversation, main.checkpoint_id))
    rows: list[Frame] = []
    observed = []
    offset = 0
    access = await returned_turns(db, ctx, conversation.id)
    part: list[Frame] = []
    retired = []
    for n, (source, checkpoint) in enumerate(sources):
        snapshot = await load_ag_ui_snapshot(db, source, ctx)
        permitted = await db.scalars(
            select(ConversationRun.id).where(
                private_run_predicate(ctx),
                ConversationRun.conversation_id == source.id,
                ConversationRun.status == "completed",
                ConversationRun.agent_id == source.agent_id,
                ConversationRun.run_source == "CHAT",
                ConversationRun.source.in_(("chat", "resume")),
            )
        )
        completed = set(permitted)
        part = visible_chain(
            snapshot,
            {str(uid) for uid in completed - access.denied},
            questions=frozenset(map(str, completed & access.questions)),
        )
        observed.append((source.id, checkpoint, snapshot.output_policy_version))
        rows.extend(replace(frame, seq=offset + frame.seq) for frame in part)
        offset += len(snapshot.message_links)
        if n < len(prior):
            retired.append((prior[n], offset))
    if len({f.mid for f in rows}) != len(rows):
        raise stale_context()
    if policy.mode != "off":
        safe = []
        for frame in rows:
            text = await inspect_text(policy, frame.text)
            safe.append(replace(frame, text=await inspect_text(policy, text, direction="egress")))
        rows = safe
    rows = await retain_current_decisions(db, ctx, retired, rows)
    withdrawn = await reconcile(db, ctx, target, rows, policy.version)
    if isinstance(request, Boundary) or request.kind == "summary":
        active_ids = {f.mid for f in part}
        result = await boundary_summary(
            db, ctx, target, [f for f in rows if f.mid in active_ids], policy.version, request
        )
    else:
        result = answer(rows, request, withdrawn=withdrawn, timeline=timeline, focus=focus)
    for item in result["items"]:
        item["text"] = await inspect_text(policy, item["text"], direction="egress")
    await resolve_main_target(db, ctx, conversation.id, main)
    for cid, checkpoint, version in observed:
        live = await require_private_conversation(db, cid, ctx)
        if live.agent_id != conversation.agent_id:
            raise conversation_not_found()
        await require_snapshot_policy(
            db, live, ctx, version=version, selected_checkpoint=checkpoint
        )
    if access != await returned_turns(db, ctx, conversation.id):
        raise conversation_not_found()
    if not await allowed(db, ctx) or policy != (await read_private_text_policy(db, ctx.tenant_id)):
        raise conversation_not_found()
    return result
