"""Recheck private directory links without publishing protected tool inputs or output."""

import json
from collections.abc import Collection, Mapping
from uuid import UUID

from ag_ui.core import AssistantMessage
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_platform import NAME
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.published_conversation import PublishedConversationContext
from app.conversation_gate.metadata import VisibleTitles
from app.conversation_gate.policy import read_private_text_policy
from app.exceptions import AppError
from app.feature_settings import CHAT_PAST_CONVERSATIONS, effective_setting
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.schemas.ag_ui_snapshot import AgUiSnapshot, SnapshotAgentResult
from app.services import agent_access_views
from app.services.ag_ui_reference_labels import (
    _sources,
    current_reference_context,
    visible_reference_label,
)
from app.services.ag_ui_snapshot_history import SnapshotMessageRef
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.moldy_context import resolve_main_target
from app.services.moldy_directory_links import restore


def _read_links(message: ToolMessage, kind: str, run: ConversationRun) -> list[SnapshotAgentResult]:
    if (
        message.status != "success"
        or message.name != NAME
        or not isinstance(message.content, str)
        or len(message.content) > 65536
    ):
        return []
    try:
        data = json.loads(message.content)
        if (
            not isinstance(data, dict)
            or data.get("reference_only") is not True
            or data.get("explicit")
            or data.get("unavailable")
        ):
            return []
        rows = data.get("items")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 5:
            return []
        if not all(isinstance(row, dict) for row in rows):
            return []
        return restore(run, kind, message.tool_call_id, data, rows)
    except (ValueError, RecursionError):
        return []


def _root_searches(
    entries: tuple[SnapshotMessageRef, ...],
    owners: Mapping[str, UUID],
    roots: Mapping[str, ConversationRun],
) -> dict[str, list[SnapshotAgentResult]]:
    pending: dict[str, tuple[str, str]] = {}
    found: dict[str, list[SnapshotAgentResult]] = {}
    for ref in entries:
        message = ref.message
        if (
            not ref.checkpoint_id
            or not isinstance(message, (ToolMessage, AIMessage))
            or not message.id
        ):
            continue
        owner = str(owners.get(message.id))
        if owner not in roots:
            continue
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                if call["name"] != NAME:
                    continue
                kind = call["args"].get("kind")
                if kind in ("agent", "conversation", "selected"):
                    pending.pop(owner, None)
                    found.pop(owner, None)
                    if kind != "selected" and (call_id := call.get("id")):
                        pending[owner] = (call_id, kind)
        elif owner in pending and pending[owner][0] == message.tool_call_id:
            _, kind = pending.pop(owner)
            if candidates := _read_links(message, kind, roots[owner]):
                found[owner] = candidates
    return found


async def restore_agent_results(
    db: AsyncSession,
    ctx: OrgContext,
    conversation: Conversation,
    snapshot: AgUiSnapshot,
    entries: tuple[SnapshotMessageRef, ...],
    owners: Mapping[str, UUID],
    runs: Mapping[UUID, ConversationRun],
    secrets: Collection[str],
    *,
    proven: Mapping[UUID, ConversationRun],
    protected: bool,
) -> None:
    from app.services.moldy_selections import selected_agent_versions

    if not conversation.agent_id or isinstance(ctx, PublishedConversationContext):
        return
    roots = {
        str(rid): run
        for rid, run in runs.items()
        if run.status == "completed"
        and run.source == "chat"
        and run.conversation_id == conversation.id
        and run.agent_id == conversation.agent_id
        and run.user_id == ctx.user_id
        and run.org_id == ctx.org_id
        and run.tenant_id == ctx.tenant_id
        and (run.metadata_json or {}).get(NAME)
    }
    if not roots:
        return
    found = _root_searches(entries, owners, roots) if protected else {}
    selected = {
        str(run.id): key
        for key, run in proven.items()
        if str(run.id) in roots
        and (run.metadata_json or {}).get("queue_input_id") == str(key)
        and (run.metadata_json or {}).get("moldy_selection_input") == str(key)
    }
    if not found and not selected:
        return
    answers = {
        m.id: m.content
        for m in snapshot.messages
        if isinstance(m, AssistantMessage)
        and not m.subagent_run_id
        and m.content
        and not m.tool_calls
    }
    links = {
        link.physical_run_id: link
        for link in snapshot.message_links
        if (link.physical_run_id in found or link.physical_run_id in selected)
        and link.message_id in answers
        and not link.subagent_run_id
        and not link.parent_tool_call_id
        and str(owners.get(link.message_id)) == link.physical_run_id
    }
    if not links:
        return
    try:
        current = await current_reference_context(db, ctx, conversation)
        if not current:
            return
        marker = current.model_dump(mode="json")
        visible = {
            key: rows
            for key, rows in found.items()
            if key in links and (roots[key].metadata_json or {}).get(NAME) == marker
        }
        ids = {x.agent_id for rows in visible.values() for x in rows}
        picks = {
            rid: key
            for rid, key in selected.items()
            if rid in links and (roots[rid].metadata_json or {}).get(NAME) == marker
        }
        versions = await selected_agent_versions(db, ctx, current, set(picks.values()))
        ids.update(agent for targets in versions.values() for agent in targets)
        if not ids:
            return
        policy = await read_private_text_policy(db, ctx.tenant_id)
        titles = VisibleTitles(policy)
        ready: dict[str, list[SnapshotAgentResult]] = {}
        for rid, rows in visible.items():
            text = answers[links[rid].message_id]
            for row in rows:
                if row.name in text and await visible_reference_label(row.name, titles, secrets):
                    ready.setdefault(rid, []).append(row)
        origins = {r.conversation_id for rows in ready.values() for r in rows if r.conversation_id}
        sources: set[tuple[UUID, UUID]] = set()
        if origins and (await effective_setting(db, CHAT_PAST_CONVERSATIONS, ctx)).value is True:
            scope = ResourceContextScope(ctx, conversation.agent_id, conversation.id)
            matches = await db.execute(
                _sources(scope)
                .add_columns(Conversation.agent_id)
                .where(Conversation.id.in_(origins), Conversation.id != conversation.id)
            )
            sources.update(matches.tuples().all())
        if not ready and not versions:
            return
        agents = await agent_access_views.search_entries(
            db, current_authz(), ctx, lambda entry: (0, 0.0) if entry.id in ids else None, len(ids)
        )
        entries_by_id = {a.id: a for a in agents}
        for rid, key in picks.items():
            text = answers[links[rid].message_id]
            for aid, revision in versions.get(key, {}).items():
                entry = entries_by_id.get(aid)
                if (
                    entry
                    and entry.updated_at.isoformat() == revision
                    and 0 < len(entry.name) <= 200
                    and entry.name in text
                    and await visible_reference_label(entry.name, titles, secrets)
                    and not any(item.agent_id == aid for item in ready.get(rid, []))
                ):
                    ready.setdefault(rid, []).append(
                        SnapshotAgentResult(name=entry.name, agent_id=aid)
                    )
        if policy.version != (await read_private_text_policy(db, ctx.tenant_id)).version:
            return
        await resolve_main_target(db, ctx, conversation.id, current)
        for rid, rows in ready.items():
            allowed = [
                r
                for r in rows
                if (directory_entry := entries_by_id.get(r.agent_id))
                and directory_entry.name == r.name
                and (not r.conversation_id or (r.conversation_id, r.agent_id) in sources)
            ]
            if allowed:
                links[rid].agent_results = allowed[:5]
    except AppError:
        return
