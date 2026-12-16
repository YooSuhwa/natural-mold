"""Run a profiled skill within the conversation's private intermediate directory."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from opensandbox import Sandbox
from opensandbox.exceptions import SandboxException
from sqlalchemy import select

from app import sandbox_controls
from app.agent_runtime import goal_sandbox_provider as provider
from app.agent_runtime import personal_sandbox_files, skill_sandbox
from app.agent_runtime.skill_sandbox import SkillRunResult, SkillSandboxError
from app.config import settings
from app.database import SessionTenant, tenant_session
from app.feature_settings import WORKSPACE_RETENTION_SECONDS, numeric_limit, stored_values
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, SkillToolContext
from app.models.organization import Organization
from app.services import goal_sandbox_leases as leases
from app.services import goal_sandbox_pool as pool
from app.services.cancel_deferred import finish_then_cancel
from app.services.goal_sandbox_artifacts import check_goal_output_destinations, index_goal_outputs
from app.services.goal_sandbox_personal import offline_package
from app.services.goal_sandbox_policy import resolve_goal_sandbox_scope
from app.services.goal_sandbox_profile import skill_tree_digest

logger = logging.getLogger(__name__)


async def run_if_eligible(
    ctx: SkillToolContext,
    descriptor: SkillRuntimeDescriptor,
    args: list[str],
    *,
    skill_dir: Path,
    env: dict[str, str],
    timeout_seconds: float,
) -> SkillRunResult | None:
    if (
        not settings.goal_sandbox_enabled
        or not ctx.goal_sandbox_run_id
        or ctx.requires_sandbox
        or ctx.audit_kind != "execute_in_skill"
        or descriptor.slug in skill_sandbox.HOST_WORKSPACE_SKILLS
        or descriptor.credential_bindings
        or (descriptor.execution_profile or {}).get("network_domains")
        or (descriptor.execution_profile or {}).get("requires_network")
        or set(env) - {"PYTHONPATH", "HOME", "SKILL_OUTPUT_DIR", "OUTPUTS_DIR"}
    ):
        return None
    policy = sandbox_controls.override()
    if policy is not None and not (policy.enabled and policy.reuse):
        return None
    local = settings.personal_docker
    files = await asyncio.to_thread(
        skill_sandbox.read_skill_tree, skill_dir, settings.skill_max_package_bytes
    )
    if local and not await asyncio.to_thread(offline_package, files):
        return None
    digest = await asyncio.to_thread(skill_tree_digest, files)
    actor = SessionTenant(ctx.tenant_id, ctx.user_id)
    async with tenant_session(actor) as db:
        scope = await resolve_goal_sandbox_scope(db, ctx, descriptor, skill_hash=digest)
        if scope is None:
            return None
        org_settings = await db.scalar(
            select(Organization.settings).where(
                Organization.id == scope.org_id, Organization.tenant_id == scope.tenant_id
            )
        )
        retention_seconds = numeric_limit(
            WORKSPACE_RETENTION_SECONDS, stored_values(None, org_settings)
        )
        ttl = timedelta(seconds=timeout_seconds + 240)
        claim = await leases.acquire(db, scope, ttl=ttl, standby=pool.take if local else None)
        if claim is None:
            raise SkillSandboxError("this conversation workspace is currently in use.")
        await db.commit()

    sandbox: Sandbox | None = None
    released = False
    confirmed_failure = False
    timer = _Phases(claim)
    try:
        if claim.action == "create" and claim.provider_id is not None:
            # No skill or input has been delivered. A stale standby can be
            # retired here, but a user command must never be retried.
            confirmed_failure = True
            try:
                async with asyncio.timeout(5):
                    sandbox = await provider.open_workspace(
                        workspace_id=claim.workspace_id,
                        action="warm",
                        provider_id=claim.provider_id,
                        timeout_seconds=timeout_seconds,
                        retention_seconds=retention_seconds,
                    )
            except Exception as exc:
                logger.warning("Standby unavailable before execution: %s", type(exc).__name__)
                async with tenant_session(actor) as db:
                    authorized = await resolve_goal_sandbox_scope(
                        db, ctx, descriptor, skill_hash=digest
                    )
                    if authorized != scope or not await leases.abandon(
                        db, claim, confirmed_failure=True
                    ):
                        raise SkillSandboxError(
                            "conversation workspace authorization changed."
                        ) from exc
                    fresh = await leases.acquire(db, scope, ttl=ttl)
                    if fresh is None or fresh.action != "create":
                        raise SkillSandboxError("conversation workspace is unavailable.") from exc
                    await db.commit()
                claim = fresh
                timer.fallback(fresh)
                confirmed_failure = False
        if sandbox is None:
            sandbox = await provider.open_workspace(
                workspace_id=claim.workspace_id,
                action=claim.action,
                provider_id=claim.provider_id,
                timeout_seconds=timeout_seconds,
                retention_seconds=retention_seconds,
            )
        async with tenant_session(actor) as db:
            authorized = await resolve_goal_sandbox_scope(db, ctx, descriptor, skill_hash=digest)
            if authorized != scope:
                raise SkillSandboxError("conversation workspace authorization or lease changed.")
            if claim.action == "create":
                attached = await leases.bind_provider(db, claim, sandbox.id)
            else:
                attached = claim.provider_id == sandbox.id and await leases.lock_writer(db, claim)
            if not attached:
                raise SkillSandboxError("conversation workspace authorization or lease changed.")
            await db.commit()
        if local:
            pool.record_activity()
        timer.mark("open")
        await provider.prepare_workspace(
            sandbox, files, new=claim.action == "create", skill_hash=digest
        )
        inputs = {}
        if local:
            inputs = await asyncio.to_thread(
                personal_sandbox_files.inputs_for_call, ctx.output_dir, args
            )
            await personal_sandbox_files.stage_inputs(sandbox, inputs)
        timer.mark("skill_delivery")
        async with tenant_session(actor) as db:
            authorized = await resolve_goal_sandbox_scope(db, ctx, descriptor, skill_hash=digest)
            if authorized != scope or not await leases.lock_writer(db, claim):
                raise SkillSandboxError(
                    "conversation workspace authorization changed before execution."
                )
            await db.commit()
        confirmed_failure = False
        run = await skill_sandbox.run_command(
            sandbox,
            args,
            {**env, "MOLDY_GOAL_WORK_DIR": provider.WORK_DIR},
            timeout_seconds,
            verified_stream=local,
        )
        timer.mark("execution")
        stdout = run.stdout
        if run.returncode == 0 and not run.timed_out:
            outputs = (
                await provider.collect_outputs(sandbox, inputs=inputs)
                if inputs
                else await provider.collect_outputs(sandbox)
            )
            if local:
                stdout = await personal_sandbox_files.preserve_outputs(
                    sandbox, ctx.output_dir, outputs, stdout, UUID(ctx.goal_sandbox_run_id)
                )
            manifest = provider.output_manifest(outputs)
            async with tenant_session(actor) as db:
                if not await leases.record_outputs_ready(
                    db, claim, manifest=manifest, run_id=UUID(ctx.goal_sandbox_run_id)
                ):
                    raise SkillSandboxError(
                        "conversation workspace lease expired before output collection."
                    )
                await db.commit()
            async with tenant_session(actor) as db:
                authorized = await resolve_goal_sandbox_scope(
                    db, ctx, descriptor, skill_hash=digest, in_flight=scope
                )
                if authorized != scope or not await leases.lock_writer(db, claim):
                    raise SkillSandboxError(
                        "conversation workspace authorization changed before publishing."
                    )
                await check_goal_output_destinations(
                    db, scope=scope, run_id=UUID(ctx.goal_sandbox_run_id), manifest=manifest
                )
                await finish_then_cancel(
                    asyncio.to_thread(provider.publish_outputs, ctx.output_dir, outputs)
                )
                await index_goal_outputs(
                    db,
                    scope=scope,
                    run_id=UUID(ctx.goal_sandbox_run_id),
                    directory=ctx.output_dir,
                    manifest=manifest,
                )
                if not await leases.finish(db, claim, manifest=manifest):
                    raise SkillSandboxError(
                        "conversation workspace lease expired before publication."
                    )
                await db.commit()
                released = True
            timer.mark("publish")
        elif local and not run.timed_out and run.returncode is not None and run.returncode > 0:
            confirmed_failure = True
        if local:
            pool.record_completion()
        timer.log()
        return SkillRunResult(
            stdout, run.stderr, run.returncode, run.timed_out, sandbox_id=sandbox.id
        )
    except SandboxException as exc:
        if (
            sandbox is None
            and claim.action == "create"
            and claim.provider_id is None
            and skill_sandbox.at_capacity(exc)
        ):
            # Admission was denied before provisioning or dispatch of a command.
            confirmed_failure = True
            raise SkillSandboxError(skill_sandbox.CAPACITY_ERROR) from exc
        logger.warning("goal sandbox request failed: %s", type(exc).__name__)
        raise SkillSandboxError("conversation workspace is unavailable.") from exc
    finally:
        try:
            if not released:
                await finish_then_cancel(_abandon(actor, claim, confirmed_failure))
        finally:
            if sandbox is not None:
                await finish_then_cancel(sandbox.close())


class _Phases:
    """Milliseconds per sandbox phase (D2): start or reattach, skill delivery, execution
    and output publication, so a deployment can see what a reused workspace saves."""

    def __init__(self, claim: leases.SandboxClaim) -> None:
        self._claim = claim
        self._started = self._last = time.perf_counter()
        self._timings: dict[str, int] = {}

    def fallback(self, claim: leases.SandboxClaim) -> None:
        self._claim = claim
        self._timings["warm_fallback"] = 1

    def mark(self, phase: str) -> None:
        now = time.perf_counter()
        self._timings[f"{phase}_ms"] = int((now - self._last) * 1000)
        self._last = now

    def log(self) -> None:
        total = int((time.perf_counter() - self._started) * 1000)
        if self._claim.action == "create":
            self._timings["warm_hit"] = int(self._claim.provider_id is not None)
        payload = " ".join(f"{k}={v}" for k, v in {**self._timings, "total_ms": total}.items())
        logger.info(
            "goal_sandbox_timing workspace=%s action=%s %s",
            self._claim.workspace_id,
            self._claim.action,
            payload,
        )


async def _abandon(
    actor: SessionTenant, claim: leases.SandboxClaim, confirmed_failure: bool
) -> None:
    async with tenant_session(actor) as db:
        await leases.abandon(db, claim, confirmed_failure=confirmed_failure)
        await db.commit()
