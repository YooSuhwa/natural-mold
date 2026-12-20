"""Pin inline choices to a main input without retaining unchecked display text."""

from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import current_web_ingress_policy
from app.error_codes import conversation_not_found
from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyContext, MoldyRequest, MoldyStep, MoldyWork
from app.schemas.moldy import CandidateKind, MainContext
from app.schemas.moldy_selection import ComposerRefs, Inline, Resource, Target
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.chat_resource_context_payload import frozen_resource_context_from_payload
from app.services.moldy_candidates import exact_targets
from app.services.moldy_context import resolve_main_target, stale_context
from app.services.moldy_sessions import owner

OP = "chat.selection"
FEATURES = {
    "agent.draft": ("/에이전트 만들기", "/Create agent"),
    "task.start": ("/업무 시작", "/Start task"),
}
KINDS: dict[str, CandidateKind] = {k: k for k in ("agent", "skill", "tool", "mcp_tool", "room")}


@dataclass(frozen=True)
class Choice:
    key: str
    uid: UUID | None
    version: str

    @property
    def role(self) -> str:
        return self.key.split(":", 1)[1]

    def signature(self) -> list[str]:
        return [self.key, str(self.uid), self.version]


def digest(main: MainContext, policy: str, choices: list[Choice]) -> str:
    return ag_ui_request_digest(
        [main.model_dump(mode="json"), policy, [c.signature() for c in choices]]
    )


async def _require_link(db: AsyncSession, ctx: OrgContext, key: UUID, position: int) -> None:
    from app.authz.moldy_links import approved_step
    from app.exceptions import AppError
    from app.models.mcp_tool import AgentMcpToolLink
    from app.services.moldy_sessions import profile_for

    profile = await profile_for(db, ctx)
    if profile is None:
        raise conversation_not_found()
    link = await db.scalar(
        select(AgentMcpToolLink)
        .filter_by(agent_id=profile.agent_id, mcp_tool_id=key)
        .execution_options(populate_existing=True)
    )
    if not link:
        raise AppError(
            "MOLDY_LINK_REQUIRED",
            "선택한 도구를 몰디에 연결한 뒤 요청을 다시 보내세요.",
            status=409,
            details={"position": position},
        )
    if not await approved_step(db, ctx, link, "mcp_tool"):
        raise stale_context()


async def authorized(
    db: AsyncSession,
    ctx: OrgContext,
    choices: list[Choice],
    policy_version: str,
    displays: dict[str, str] | None = None,
) -> list[dict]:
    policy = await current_web_ingress_policy(db, ctx.tenant_id)
    if policy.version != policy_version:
        raise stale_context()
    targets = await exact_targets(
        db, ctx, current_authz(), {KINDS[c.role] for c in choices if c.role in KINDS}
    )
    items = []
    for choice in choices:
        role = choice.role
        display = displays.get(choice.key) if displays else None
        if role == "resource":
            continue
        if role in FEATURES:
            if choice.version != "1" or choice.uid is not None:
                raise stale_context()
            if display and display not in FEATURES[role]:
                raise HTTPException(422, "Feature label does not match")
            items.append({"kind": "feature", "operation": role, "position": int(choice.key[:3])})
            continue
        item = targets.get((role, choice.uid)) if choice.uid else None
        if not item:
            raise conversation_not_found()
        if choice.version != item.revision:
            raise stale_context()
        prefix = "@" if role in ("room", "agent") else "/"
        if display and display != prefix + item.label:
            raise HTTPException(422, "Selection label does not match")
        if await inspect_text(policy, item.label, direction="egress") != item.label:
            raise conversation_not_found()
        items.append(
            {
                "position": int(choice.key[:3]),
                **item.model_dump(mode="json", include={"id", "kind", "label", "revision", "url"}),
            }
        )
    for item in items:
        if item["kind"] == "mcp_tool":
            await _require_link(db, ctx, UUID(item["id"]), item["position"])
    return items


async def saved(
    db: AsyncSession,
    ctx: OrgContext,
    conversation_id: UUID,
    input_id: UUID,
    *,
    receipt: MainContext | None = None,
) -> tuple[MainContext, str, list[Choice]] | None:
    request = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == OP,
            MoldyRequest.request_id == input_id,
        )
    )
    if not request:
        return None
    rows = (
        await db.execute(
            select(MoldyWork, MoldyStep, MoldyContext.checkpoint_id)
            .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
            .join(MoldyContext, MoldyContext.main_conversation_id == MoldyWork.conversation_id)
            .where(
                private_scope_predicate(MoldyWork, ctx),
                private_scope_predicate(MoldyStep, ctx),
                private_scope_predicate(MoldyContext, ctx),
                MoldyContext.execution_conversation_id == conversation_id,
                MoldyWork.id == request.target_id,
                MoldyWork.operation == OP,
                MoldyStep.args_ref == input_id,
                MoldyStep.args_hash == request.request_hash,
            )
            .order_by(MoldyStep.step_key)
            .execution_options(populate_existing=True)
        )
    ).all()
    if not rows:
        raise conversation_not_found()
    work, first, checkpoint = rows[0]
    if work.main_generation is None or not first.policy_ref:
        raise stale_context()
    main = MainContext(
        main_conversation_id=work.conversation_id,
        main_generation=work.main_generation,
        context_revision=work.revision,
        checkpoint_id=receipt.checkpoint_id if receipt else checkpoint,
    )
    if receipt and main != receipt:
        raise stale_context()
    await resolve_main_target(db, ctx, conversation_id, main, replay=receipt is not None)
    choices = [Choice(s.step_key, s.source_ref, s.target_version or "") for _, s, _ in rows]
    if digest(main, first.policy_ref, choices) != request.request_hash:
        raise stale_context()
    return main, first.policy_ref, choices


async def selected(
    db: AsyncSession,
    ctx: OrgContext,
    conversation_id: UUID,
    input_id: UUID,
    *,
    replace: bool = False,
    receipt: MainContext | None = None,
) -> list[dict]:
    stored = await saved(db, ctx, conversation_id, input_id, receipt=receipt)
    if not stored:
        return []
    _, policy, choices = stored
    items = await authorized(db, ctx, choices, policy)
    if replace:
        raise stale_context()
    return items


async def recheck_receipt(
    db: AsyncSession,
    ctx: OrgContext,
    conversation_id: UUID,
    input_id: UUID,
    main: MainContext | None,
) -> list[dict]:
    from app.authz.conversation_input_scope import owned_input_predicate
    from app.services.chat_resource_context import ChatResourceContextResolver
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError
    from app.services.chat_resource_context_sources import ResourceContextScope

    row = (
        await db.execute(
            select(ConversationRunInput.agent_id, ConversationRunInput.input_payload).where(
                owned_input_predicate(ctx),
                ConversationRunInput.conversation_id == conversation_id,
                ConversationRunInput.id == input_id,
            )
        )
    ).one_or_none()
    if not row or not row.agent_id:
        raise conversation_not_found()
    items = await selected(db, ctx, conversation_id, input_id, receipt=main)
    if frozen := frozen_resource_context_from_payload(row.input_payload):
        scope = ResourceContextScope(ctx, row.agent_id, conversation_id)
        try:
            await ChatResourceContextResolver(db, scope).reauthorize(frozen)
        except ResourceContextNotFoundError as exc:
            raise conversation_not_found() from exc
    return items


async def bind(
    db: AsyncSession,
    ctx: OrgContext,
    row: ConversationRunInput,
    main: MainContext | None,
    refs: ComposerRefs | None,
    retry: UUID | None,
) -> None:
    choices: list[Choice] = []
    displays = {}
    if retry:
        stored = await saved(db, ctx, row.conversation_id, retry)
        if not stored:
            return
        original, policy, choices = stored
        if main != original:
            raise stale_context()
    elif refs and main:
        await resolve_main_target(db, ctx, row.conversation_id, main)
        policy = (await current_web_ingress_policy(db, ctx.tenant_id)).version
        targets = {b.key: b for b in refs.bindings}
        for i, segment in enumerate(refs.segments):
            if isinstance(segment, Inline):
                binding = targets[segment.ref]
                role, uid = (
                    (binding.kind, binding.id)
                    if isinstance(binding, Target)
                    else (binding.id, None)
                )
                choice = Choice(f"{i:03d}:{role}", uid, binding.revision)
                displays[choice.key] = segment.display
                choices.append(choice)
            elif isinstance(segment, Resource):
                frozen = frozen_resource_context_from_payload(row.input_payload)
                if not frozen or segment.resource_index >= len(frozen.resources):
                    raise HTTPException(422, "Invalid resource index")
                resource = frozen.resources[segment.resource_index]
                if segment.display not in (resource.resolved_label, "@" + resource.resolved_label):
                    raise HTTPException(422, "Resource label does not match")
                choices.append(Choice(f"{i:03d}:resource", resource.id, resource.source_version))
    else:
        return
    if not main:
        raise stale_context()
    await authorized(db, ctx, choices, policy, displays)
    signature = digest(main, policy, choices)
    work = MoldyWork(
        **owner(ctx),
        conversation_id=main.main_conversation_id,
        main_generation=main.main_generation,
        execution_mode="inline",
        operation=OP,
        state="ready",
        revision=main.context_revision,
    )
    db.add(work)
    await db.flush()
    db.add(
        MoldyRequest(
            **owner(ctx),
            operation=OP,
            request_id=row.id,
            request_hash=signature,
            target_id=work.id,
            main_generation=main.main_generation,
        )
    )
    db.add_all(
        [
            MoldyStep(
                **owner(ctx),
                work_id=work.id,
                step_key=c.key,
                state="ready",
                source_ref=c.uid,
                args_ref=row.id,
                args_hash=signature,
                target_version=c.version,
                policy_ref=policy,
            )
            for c in choices
        ]
    )
    await db.flush()


async def selected_agent_versions(
    db: AsyncSession, ctx: OrgContext, main: MainContext, input_ids: set[UUID]
) -> dict[UUID, dict[UUID, str]]:
    """Batch-check selection receipts before the current directory permission check."""
    from itertools import batched, groupby

    if not input_ids:
        return {}
    version = (await current_web_ingress_policy(db, ctx.tenant_id)).version
    result: dict[UUID, dict[UUID, str]] = {}
    for page in batched(input_ids, 256):
        rows = await db.execute(
            select(MoldyRequest.request_id, MoldyRequest.request_hash, MoldyStep)
            .select_from(MoldyRequest)
            .join(MoldyWork, MoldyWork.id == MoldyRequest.target_id)
            .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
            .where(
                private_scope_predicate(MoldyRequest, ctx),
                private_scope_predicate(MoldyWork, ctx),
                private_scope_predicate(MoldyStep, ctx),
                MoldyRequest.operation == OP,
                MoldyRequest.request_id.in_(page),
                MoldyRequest.main_generation == main.main_generation,
                MoldyWork.operation == OP,
                MoldyWork.main_generation == main.main_generation,
                MoldyWork.conversation_id == main.main_conversation_id,
                MoldyWork.revision == main.context_revision,
            )
            .order_by(MoldyRequest.request_id, MoldyStep.step_key)
            .execution_options(populate_existing=True)
        )
        for key, group in groupby(rows, lambda row: row[0]):
            values = list(group)
            signature = values[0][1]
            if any(
                s.args_ref != key or s.args_hash != signature or s.policy_ref != version
                for _, _, s in values
            ):
                continue
            choices = [
                Choice(s.step_key, s.source_ref, s.target_version or "") for _, _, s in values
            ]
            if digest(main, version, choices) == signature:
                result[key] = {c.uid: c.version for c in choices if c.uid and c.role == "agent"}
    return result


async def queue_references(
    db: AsyncSession, ctx: OrgContext, cid: UUID, ids: set[UUID]
) -> dict[UUID, list[dict] | None]:
    from app.exceptions import AppError

    if not ids:
        return {}
    keys = await db.scalars(
        select(MoldyRequest.request_id).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == OP,
            MoldyRequest.request_id.in_(ids),
        )
    )
    result: dict[UUID, list[dict] | None] = {}
    for uid in keys:
        try:
            items = await selected(db, ctx, cid, uid)
            result[uid] = [
                {
                    k: v
                    for k, v in item.items()
                    if k in {"kind", "id", "revision", "position", "operation"}
                }
                for item in items
            ]
        except (AppError, HTTPException) as exc:
            status = exc.status if isinstance(exc, AppError) else exc.status_code
            if status not in (403, 404, 409, 422):
                raise
            result[uid] = None
    return result


async def require_preserved_choices(
    db: AsyncSession,
    ctx: OrgContext,
    queued: ConversationRunInput,
    text: str,
    *,
    receipt: MainContext | None = None,
) -> None:
    from collections import Counter

    from app.schemas.chat_resource_context import INTERNAL_RESOURCE_CONTEXT_KEY
    from app.services.conversation_gate_queue_display import _complete_input_text

    stored = await saved(db, ctx, queued.conversation_id, queued.id, receipt=receipt)
    if not stored:
        return
    _, policy, choices = stored
    if INTERNAL_RESOURCE_CONTEXT_KEY in queued.input_payload or any(
        c.role == "resource" for c in choices
    ):
        raise stale_context()
    items = await authorized(db, ctx, choices, policy)
    original = _complete_input_text(queued.input_payload)
    if not original:
        raise stale_context()
    tokens = []
    for item in items:
        if item["kind"] == "feature":
            matches = [v for v in FEATURES[item["operation"]] if v in original]
            if len(matches) != 1:
                raise stale_context()
            tokens.append(matches[0])
        else:
            tokens.append(("@" if item["kind"] in ("agent", "room") else "/") + item["label"])
    for value in (original, text):
        if any(value.count(token) != count for token, count in Counter(tokens).items()):
            raise stale_context()
        start = 0
        for token in tokens:
            index = value.find(token, start)
            if index < 0:
                raise stale_context()
            start = index + len(token)
