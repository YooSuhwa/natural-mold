"""Private UI chat. Persist only server identities and digests, never executable input."""

import asyncio
import re
import shlex
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import sandbox_controls
from app.authz.execution_access import Pins, check_access, utc
from app.chat_recovery.fence import RunFence, lock_run_fence
from app.config import settings
from app.guardrails.policy import resolve_tool_risk
from app.marketplace import skill_execution_profiles as profiles
from app.marketplace.skill_runtime import skill_directories
from app.models.conversation_artifact import ConversationArtifact
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.organization import Tenant
from app.models.skill_execution import SkillPlan, SkillPlanRun, SkillPolicySnapshot
from app.services.artifacts import chat_revisions, conversions, document_engine
from app.services.document_studio import chat_draft, sources
from app.services.execution_contract.identity import ContractError, digest, fingerprints

MANAGED = frozenset({"execute_in_skill", "export_saved_pdf"})


def scope(fence: RunFence) -> dict:
    ctx = fence.tenant
    return {
        "tenant_id": ctx.tenant_id,
        "org_id": ctx.org_id,
        "user_id": ctx.user_id,
        "conversation_id": fence.conversation_id,
    }


def require(ok: object, reason: str = "scope_changed") -> None:
    if not ok:
        raise ContractError(reason)


def fingerprint(value: object) -> str:
    key, hash_value = next(iter(fingerprints(value).items()))
    return key + ":" + hash_value


async def authorize(
    db: AsyncSession, fence: RunFence, action: str, extra: tuple = ()
) -> tuple[Participant, ExecutionRequest, int]:
    from app.authz.execution_mode import available

    require(fence.contract_version == 1 and available(fence.tenant.tenant_id, fence.tenant.org_id))
    actor = (
        await db.scalars(
            select(Participant).filter_by(
                run_id=fence.run_id,
                tenant_id=fence.tenant.tenant_id,
                org_id=fence.tenant.org_id,
                parent_path_id=None,
            )
        )
    ).one()
    require(actor.credential_subject_user_id == fence.tenant.user_id and actor.actor_agent_id)
    decision = await check_access(
        db, actor.participant_id, action, Pins(fence.tenant, (*fence.credentials, *extra))
    )
    require(decision.allowed and decision.epoch is not None, "access_revoked")
    run = await lock_run_fence(db, fence)
    req = await db.get_one(ExecutionRequest, actor.request_id)
    require(run.conversation_id == req.conversation_id == fence.conversation_id and req.root_run_id)
    return actor, req, int(decision.epoch or 0)


async def policy_key(db: AsyncSession, tenant_id: UUID) -> str:
    return (await current_policy(db, tenant_id))[1]


async def current_policy(db: AsyncSession, tenant_id: UUID):
    tenant = await db.get_one(Tenant, tenant_id, populate_existing=True)
    company = await resolve_tool_risk(db, tenant_id, "standard")
    values = tenant.settings or {}
    guardrails = values.get("guardrails")
    marker = [
        values.get("skill_verified_since"),
        guardrails if isinstance(guardrails, dict) else None,
    ]
    if "runtime_capabilities" in values:
        marker.append(values["runtime_capabilities"])
    if company is None:
        return None, digest(marker)
    return company, digest(
        [
            marker,
            dict(company.actions),
            sorted(company.always_ask),
            {
                k: {**v.to_json(), "preapproved_fingerprint": v.preapproved_fingerprint}
                if v.preapprove_tier3
                else v.to_json()
                for k, v in company.tools.items()
            },
        ]
    )


async def inputs(db: AsyncSession, fence: RunFence, names: list[str]) -> list:
    if not names:
        return []
    refs, _ = await sources.read_inputs(
        db, fence.tenant, fence.conversation_id, set(names), lock=True
    )
    return [[str(refs[n].artifact), str(refs[n].version), refs[n].sha256, "read"] for n in names]


@dataclass(frozen=True)
class Target:
    evidence: dict
    trusted: bool
    skill_id: UUID | None = None
    credentials: tuple = ()
    files: dict | None = None
    argv: tuple[str, ...] = ()
    expires: datetime | None = None
    image: object | None = None


def command_tokens(command: str) -> tuple[str, ...]:
    require(
        bool(command)
        and len(command) <= 8192
        and not re.search(r"[\0\r\n;&|`<>]|\$(?!OUTPUTS_DIR/)", command),
        "command_invalid",
    )
    try:
        return tuple(shlex.split(command))
    except ValueError as exc:
        raise ContractError("command_invalid") from exc


def parse(command: str) -> tuple[str, ...]:
    parts = command_tokens(command)
    require(
        len(parts) >= 2
        and parts[0] in ("python", "python3")
        and re.fullmatch(r"scripts/[\w-]+\.py", parts[1]),
        "command_invalid",
    )
    return ("python", *parts[1:])


async def check_company_access(db: AsyncSession, fence: RunFence) -> None:
    from app.models.conversation import Conversation
    from app.services.company_execution_settings import company_runtime_settings, skill_mode

    tenant = await db.get_one(Tenant, fence.tenant.tenant_id, populate_existing=True)
    require(company_runtime_settings(tenant).artifact_write != "disabled", "policy_blocked")
    if fence.skill_policy_mode != "compare":
        conversation = await db.get_one(Conversation, fence.conversation_id)
        require(
            fence.skill_policy_mode == "enforce" and skill_mode(tenant, conversation) == "enforce",
            "policy_blocked",
        )


async def resolve(
    db: AsyncSession,
    fence: RunFence,
    actor: Participant,
    name: str,
    args: dict,
    ctx,
    *,
    action: str = "prepare",
    plan: SkillPlan | None = None,
) -> Target:
    require(name in MANAGED)
    require(
        isinstance(args, dict) and all(isinstance(v, str) and v.strip() for v in args.values()),
        "command_invalid",
    )
    await check_company_access(db, fence)
    if name == "export_saved_pdf":
        require(set(args) == {"filename", "version_id"}, "command_invalid")
        try:
            version_id = UUID(args["version_id"])
        except ValueError as exc:
            raise ContractError("command_invalid") from exc
        refs = await chat_revisions.active(db, fence.tenant, fence.conversation_id, fence.run_id)
        filename = args["filename"]
        ext = filename.rsplit(".", 1)[-1].lower()
        require(
            ext in {"hwpx", "xlsx", "pptx", "docx"} and "pdf" in conversions.targets(ext),
            "engine_unavailable",
        )
        engines = ("print", "pdf") if ext in conversions.PRINTABLE else (ext,)
        for engine in engines:
            require(await document_engine.available(engine), "engine_unavailable")
        row = await chat_revisions.find_one(
            db,
            fence.tenant,
            fence.conversation_id,
            refs,
            cast(chat_revisions.Format, ext),
            filename,
        )
        require(
            row.current_version_id == version_id and row.display_name == filename and row.sha256,
            "version_conflict",
        )
        return Target(
            {
                "installation": None,
                "inspection": None,
                "profile": None,
                "runner": ["pdf", 1, conversions.engine_id(ext, "pdf")],
                "files": [[str(row.id), str(row.current_version_id), row.sha256, "read"]],
                "network": [],
                "connection": [],
                "output_rule": "new_pdf",
                "command_digest": fingerprint(args),
            },
            True,
        )
    require(
        set(args) == {"command", "skill_directory"}
        and ctx
        and ctx.goal_sandbox_run_id == str(fence.run_id)
    )
    directory = args["skill_directory"]
    slug = Path(directory).name
    require(
        directory.rstrip("/") in skill_directories(ctx, slug)
        and ctx.thread_id == str(fence.conversation_id)
        and ctx.user_id == fence.tenant.user_id
        and ctx.agent_id == actor.actor_agent_id
    )
    desc = ctx.descriptors.get(slug)
    comparing = fence.skill_policy_mode == "compare"
    require(
        desc and (comparing or desc.inspection_digest) and not desc.credential_bindings,
        "inspection_missing",
    )
    if not actor.actor_agent_id:
        raise ContractError("scope_changed")
    require(desc.runtime_storage_path == ctx.runtime_root / slug)
    tree = await asyncio.to_thread(
        profiles.verified_files, desc.runtime_storage_path, desc.installed_sha256
    )
    pins = Pins(
        fence.tenant,
        fence.credentials,
        policy_epoch=plan.plan["policy"][1] if plan else None,
        plan_digest=digest(plan.plan) if plan else None,
        approved_digest=plan.plan_digest if plan else None,
        approval_until=utc(plan.expires_at) if plan else None,
    )
    boundary = profiles.Boundary(
        actor.participant_id, action, pins, profiles.digest_package_files(sorted(tree.items()))
    )
    skill, proof = await profiles.inspect_link(db, fence, actor.actor_agent_id, desc.id, boundary)
    require(
        (
            skill.slug,
            skill.current_revision_id,
            skill.source_marketplace_item_id,
            skill.source_marketplace_version_id,
            skill.content_hash,
        )
        == (
            slug,
            desc.revision_id,
            desc.source_item_id,
            desc.source_version_id,
            desc.installed_sha256,
        )
        and (comparing or digest(proof.evidence()) == desc.inspection_digest),
        "inspection_changed",
    )
    profile = await profiles.registered(db, skill, proof)
    from app.skills.execution.skill_adapters import bundled_documents, verified_document

    bundled = None if profile else await bundled_documents.resolve(slug, args["command"], tree)
    cmd = bundled or parse(args["command"])
    spec = profile.spec if profile else {}
    adapter = spec.get("adapter", "isolated_script")
    if not profile and verified_document.handles(slug, cmd, tree):
        adapter = "verified_document"
    require(not spec.get("hosts") and not spec.get("credential_bindings"))
    if desc.original_storage_path != desc.runtime_storage_path:
        await asyncio.to_thread(
            profiles.verified_files, desc.original_storage_path, proof.execution_tree_hash
        )
    require(cmd[1] in tree)
    connection = proof.connection_revisions
    if adapter == "image":
        require(spec.get("adapter_version") == 1 and spec.get("image_digest"))
    files = []
    image = None
    draft_text = None
    output = "new_file"
    if adapter == "studio":
        require(
            len(cmd) == 4
            and cmd[1:3] == ("scripts/prepare.py", "--input")
            and slug in ctx.studio_publishers
        )
        try:
            draft = chat_draft.prepare(slug, cmd[3])
        except ValueError as exc:
            raise ContractError("review_changed") from exc
        require(await document_engine.available("studio"), "engine_unavailable")
        engine = document_engine.image("studio")
        files = await inputs(db, fence, list(draft.job.inputs))
        output = "review" if not draft.job.review else "publish_reviewed"
    elif adapter == "diagram":
        require(
            len(cmd) == 5
            and cmd[1] == "scripts/export_png.py"
            and re.fullmatch(
                r"\$OUTPUTS_DIR/[가-힣A-Za-z0-9][가-힣A-Za-z0-9 _()-]{0,119}\.png", cmd[3]
            )
            and cmd[4] == "2"
            and {"scripts/export_png.py", "scripts/self_check.py", "scripts/verify-geometry.py"}
            <= tree.keys()
            and await document_engine.available("diagram"),
            "engine_unavailable",
        )
        try:
            chat_draft.diagram_source(cmd[2], Path(cmd[3]).stem)
        except ValueError as exc:
            raise ContractError("draft_incomplete") from exc
        engine = document_engine.image("diagram")
    elif adapter == "verified_document":
        checked = await verified_document.load(cmd, tree, ctx)
        require(
            await document_engine.available(checked.kind)
            if action == "prepare"
            else document_engine.enabled(checked.kind),
            "engine_unavailable",
        )
        same_name = select(ConversationArtifact.id).filter_by(
            **scope(fence), logical_path=checked.name
        )
        require(
            not await db.scalar(same_name.where(ConversationArtifact.status != "deleted")),
            "version_conflict",
        )
        engine = document_engine.image(checked.kind)
        output = fingerprint(checked.name)
        draft_text = checked.text
    elif adapter == "image":
        from app.skills.execution.skill_images import quote_image

        image = await quote_image(db, fence, proof, cmd, tree, agent_id=actor.actor_agent_id)
        files = [
            [aid, version, sha, "read"] for _, version, sha, aid in image.request["references"]
        ]
        engine = image.engine
        output = "paid_image"
    else:
        from app.skills.execution.skill_adapters import isolated

        require(adapter == "isolated_script" and not connection)
        policy = sandbox_controls.override()
        require(
            settings.planned_sandbox_enabled and (policy is None or policy.enabled),
            "isolation_failed",
        )
        engine = settings.skill_sandbox_image
        if bundled:
            adapter = "bundled_document"
            output = list(bundled_documents.outputs(cmd))
        else:
            names = isolated.validate(cmd, spec)
            files = await inputs(db, fence, names)
    if profile:
        require(spec.get("adapter_version") == 1 and spec.get("image_digest") == engine)
    require(not connection or image)
    data = {
        "installation": [
            str(proof.installation_id),
            proof.source_version,
            proof.execution_tree_hash,
        ],
        "inspection": proof.evidence(),
        "profile": [str(profile.profile_id), digest(spec)] if profile else None,
        "runner": [adapter, 1, engine],
        "command_digest": fingerprint(cmd),
        "files": files,
        "output_rule": output,
        "connection": [[str(key), revision] for key, revision in connection],
        "network": [image.destination] if image else [],
    }
    if bundled and (working_input := await bundled_documents.bind_input(cmd, ctx.output_dir)):
        data["working_input"] = working_input
    if draft_text:
        data["working_input"] = fingerprint(draft_text)
    if image:
        data["price"] = image.identity()
    return Target(
        data, profile is not None, skill.id, connection, tree, cmd, proof.expires_at, image
    )


def verify(plan: SkillPlan, args: dict, name: str) -> None:
    require(
        plan.plan_digest == digest(plan.plan)
        and plan.plan["version"] == 2
        and plan.plan["contract_version"] == 1
        and plan.plan["call"] == [plan.call_id, name, fingerprint(args)]
        and plan.plan["scope"]
        == [
            str(getattr(plan, key))
            for key in ("tenant_id", "org_id", "user_id", "conversation_id", "request_id")
        ]
        and plan.plan["slot"] == [str(plan.path_id), plan.slot]
        and plan.plan["decision"] == plan.decision
        and plan.plan["reasons"] == plan.reasons
        and plan.plan["expiry"] == utc(plan.expires_at).isoformat(),
        "plan_changed",
    )


async def load(db, fence, actor, call_id):
    return await db.scalar(
        select(SkillPlan)
        .filter_by(
            **scope(fence), request_id=actor.request_id, path_id=actor.path_id, call_id=call_id
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def saved_policy(db, fence):
    from app.agent_runtime.runtime_policy import RuntimePolicySnapshotError
    from app.models.conversation import Conversation
    from app.services.conversation_runtime_policy import snapshot_from_conversation

    conversation = await db.get_one(Conversation, fence.conversation_id, populate_existing=True)
    try:
        return snapshot_from_conversation(conversation)
    except RuntimePolicySnapshotError as exc:
        raise ContractError("policy_changed") from exc


async def policy_reasons(db, fence, name, target, reasons):
    reasons = list(reasons)
    saved = await saved_policy(db, fence)
    if saved is None:
        reasons.append("legacy_unknown")
    tenant = await db.get_one(Tenant, fence.tenant.tenant_id)
    risk = ((tenant.settings or {}).get("guardrails") or {}).get("tool_risk", {})
    if risk.get("code_execution" if name == "execute_in_skill" else "write_internal") == "approval":
        reasons.append("company_forced")
    if not target.image and (not settings.skill_internal_auto or not target.trusted):
        reasons.append("explicit_execution")
    return reasons, risk, saved


def explain(reasons, image):
    if reasons:
        return "ASK", reasons
    return "AUTO", ["matched_batch_item" if image else "verified_internal"]


async def prepare(
    db, fence, actor, req, epoch, slot, call, target, reasons, *, company, parallel=False
):
    name, args, cid = call["name"], call["args"], call["id"]
    require(cid and len(cid) <= 255)
    previous = await load(db, fence, actor, cid)
    policy = [actor.policy_version, epoch, company]
    if previous:
        verify(previous, args, name)
        require(
            previous.slot == slot
            and previous.plan["target"] == target.evidence
            and previous.plan["policy"] == policy
        )
        return previous
    reasons, risk, saved = await policy_reasons(db, fence, name, target, reasons)
    if saved:
        require(saved.policy_hash == actor.policy_version, "policy_changed")
    version = digest(policy)
    snapshot = await db.scalar(
        select(SkillPolicySnapshot).filter_by(**scope(fence), policy_version=version)
    )
    if saved and snapshot and snapshot.origin == "legacy_unknown":
        reasons.append("legacy_unknown")
    expiry = min(datetime.now(UTC) + timedelta(minutes=15), utc(req.deadline))
    if target.expires:
        expiry = min(expiry, utc(target.expires))
    quote = None
    if target.image:
        from app.skills.execution.skill_images import bind_item

        quote, expiry, ask = await bind_item(
            db, fence, actor, target.image, expiry, parallel or bool(reasons)
        )
        if ask:
            reasons.append("transfer_and_cost")
    decision, reasons = explain(reasons, target.image)
    if not snapshot:
        from app.agent_runtime.runtime_policy import runtime_policy_to_json

        if saved:
            permissions = runtime_policy_to_json(saved.effective).copy()
            approval = permissions.pop("tool_approval", None)
            origin = "explicit" if approval or risk else "default"
            rules_digest = digest([company, approval])
            permissions_digest = digest([saved.source, permissions])
        else:
            origin = "legacy_unknown"
            rules_digest = company
            permissions_digest = digest(actor.policy_version)
        snapshot = SkillPolicySnapshot(
            **scope(fence),
            agent_id=actor.actor_agent_id,
            policy_version=version,
            origin=origin,
            rules_digest=rules_digest,
            permissions_digest=permissions_digest,
        )
        db.add(snapshot)
        await db.flush()
    data = {
        "version": 2,
        "contract_version": 1,
        "scope": [str(v) for v in (*scope(fence).values(), req.request_id)],
        "slot": [str(actor.path_id), slot],
        "call": [cid, name, fingerprint(args)],
        "target": target.evidence,
        "policy": policy,
        "quote": quote,
        "decision": decision,
        "expiry": expiry.isoformat(),
        "reasons": reasons,
    }
    profile = target.evidence["profile"]
    plan = SkillPlan(
        **scope(fence),
        request_id=req.request_id,
        path_id=actor.path_id,
        root_run_id=req.root_run_id,
        slot=slot,
        call_id=cid,
        snapshot_id=snapshot.snapshot_id,
        profile_id=UUID(profile[0]) if profile else None,
        plan=data,
        plan_digest=digest(data),
        decision=decision,
        reasons=reasons,
        expires_at=expiry,
        state="waiting" if decision == "ASK" else "approved",
    )
    db.add(plan)
    await db.flush()
    db.add(SkillPlanRun(**scope(fence), run_id=fence.run_id, plan_id=plan.plan_id, call_id=cid))
    if quote:
        from app.models.skill_execution import ImageItem

        item = await db.get_one(ImageItem, UUID(quote["item_id"]))
        item.plan_id = plan.plan_id
    return plan
