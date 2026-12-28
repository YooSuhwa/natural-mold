from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic_ns

from langchain_core.messages import BaseMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.run_secrets import get_run_secrets, reset_run_secrets, set_run_secrets
from app.agent_runtime.skill_builder.eval_cancellation import EvalRunCancelled
from app.authz.execution_mode import bind_org
from app.authz.org_context import OrgContext
from app.cancel_deferred import finish_then_cancel
from app.exceptions import AppError
from app.execution_digest import canonical_bytes
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.services.execution_contract.effects import Claim
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Evidence, reconcile
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.package_hash import digest_package_files

from . import evaluation_routes, evaluation_send
from .agent_charges import charge, measurements, verified_reply
from .agent_materials import AgentMaterials
from .agent_transport import PaidReply, PreparationError, PreparedCall, prepare_call
from .agent_workspace import TrialWorkspace
from .evaluation_secrets import contains_credential
from .evaluation_trials import trial_query
from .evidence import now


def _changed() -> AppError:
    return AppError("evaluation_changed", "평가 조건이 바뀌었어요. 비용을 다시 확인해 주세요.", 409)


def _check_workspace(workspace: TrialWorkspace, materials: AgentMaterials, trial: Trial) -> None:
    workspace.verify()
    hashes = materials.plan()
    if (
        workspace.slug != materials.slug
        or workspace.has_skill != (trial.arm == "with_skill")
        or workspace.scripts != (materials.scripts if workspace.has_skill else ())
        or digest_package_files(workspace.inputs.items())
        != hashes["input_hashes"].get(str(trial.case_index))
        or (
            workspace.has_skill
            and digest_package_files(workspace.skill.items()) != hashes["skill_hash"]
        )
    ):
        raise _changed()


def _contract_error(error: ContractError) -> AppError:
    if error.code == "provider_stopped":
        return AppError("provider_blocked", "모델 호출이 중지됐어요.", 409)
    if error.code == "budget_exceeded":
        return AppError("provider_over_limit", "평가 비용 한도를 초과했어요.", 409)
    return _changed()


class AgentCaller:
    def __init__(
        self,
        db: AsyncSession,
        context: SkillEvaluationContext,
        *,
        started_at: datetime,
        deadline: float,
        workspace: TrialWorkspace,
    ) -> None:
        if not isinstance(context.organization, OrgContext) or workspace.run_id != context.run_id:
            raise _changed()
        self.db = db
        self.context = context
        self.org = context.organization
        self.workspace = workspace
        self.started_at = started_at
        self.plan = deepcopy(context.config["quote"])
        start = started_at if started_at.tzinfo else started_at.replace(tzinfo=UTC)
        self._ends = start + timedelta(seconds=min(self.plan["timeout"], 3600))
        self._deadline = deadline
        self.events: list[dict] = []
        self.secrets: set[str] = set()
        self._lock = asyncio.Lock()
        self._sent: set[str] = set()
        self._stopped = False

    def metrics(self) -> dict:
        return measurements(self.events)

    def _remaining(self) -> float:
        run = (self._ends - now()).total_seconds()
        trial = self._deadline - asyncio.get_running_loop().time()
        if run <= 0:
            raise AppError("run_timeout", "평가 실행 시간이 초과됐어요.", 409)
        if trial <= 0:
            raise AppError("trial_timeout", "이번 평가의 제한 시간이 지났어요.", 409)
        timeout = min(self.plan["call_timeout"], trial, run)
        if self._stopped or not math.isfinite(trial) or not math.isfinite(timeout) or timeout <= 0:
            raise _changed()
        return timeout

    async def _current(self, slot: str | None) -> None:
        from . import agent_plan

        self._remaining()
        context = self.context
        token = set_run_secrets(None)
        try:
            materials = await agent_plan.revalidate(self.db, context, initial=False)
            self.secrets.update(get_run_secrets() or ())
        finally:
            reset_run_secrets(token)
        trial = await self.db.scalar(
            trial_query(
                self.org,
                context.run_id,
                skill_id=context.skill_id,
                set_id=context.evaluation_set_id,
            )
            .where(Trial.id == self.workspace.trial_id, Trial.status == "running")
            .execution_options(populate_existing=True)
        )
        if trial is None or self.plan != context.config["quote"]:
            raise _changed()
        if slot is not None:
            purpose = slot.partition("/")[0]
            prefix = f"{purpose}/{trial.case_index}/{trial.repeat_index}/{trial.arm}/"
            step = sum(s.startswith(prefix) for s in self._sent)
            if (
                purpose not in ("agent", "grade")
                or slot != f"{prefix}{step}"
                or step >= (10 if purpose == "agent" else 2)
                or slot not in self.plan["slots"]
                or self.plan.get("send_path") not in evaluation_send.PATHS
                or self.plan["send_path"] == "llm_gateway"
                and evaluation_send.gateway is None
            ):
                raise _changed()
        _check_workspace(self.workspace, materials, trial)

    @asynccontextmanager
    async def _fresh(self, slot: str | None = None) -> AsyncIterator[None]:
        if self.db.in_transaction():
            await self.db.commit()
        try:
            await self._current(slot)
            yield
            self.workspace.verify()
            self._remaining()
            await self.db.commit()
        except BaseException as exc:
            await self.db.rollback()
            if isinstance(exc, ContractError):
                raise _contract_error(exc) from None
            if isinstance(exc, AppError) and exc.code not in {
                "evaluation_changed",
                "run_timeout",
                "trial_timeout",
                "provider_blocked",
                "provider_over_limit",
            }:
                raise _changed() from None
            raise

    async def authorize(self) -> None:
        async with self._fresh():
            pass
        self.workspace.verify()
        self._remaining()

    async def request(
        self,
        slot: str,
        *,
        messages: list[BaseMessage],
        tools: list[dict],
        input_limit: int,
        output_limit: int,
    ) -> PaidReply:
        from . import agent_budget

        async with self._lock:
            try:
                async with self._fresh(slot):
                    route = self.plan["slot_routes"].get(slot.partition("/")[0])
                    if not route:
                        raise _changed()
                    prepared = prepare_call(
                        route=route,
                        messages=messages,
                        tools=tools,
                        input_limit=input_limit,
                        output_limit=output_limit,
                    )
                    if contains_credential(prepared.body, self.secrets):
                        self._stopped = True
                        raise PreparationError("unsafe")
                    grant = await agent_budget.claim_slot(
                        self.db, self.context, slot, started_at=self.started_at
                    )
                    if not grant.send:
                        raise _changed()
            except PreparationError as exc:
                if exc.reason_code == "evaluation_changed":
                    raise _changed() from None
                return PaidReply(reason_code=exc.reason_code)
            stamp = now()
            try:
                reply = await self._send(slot, grant, prepared)
            except BaseException:
                self._stopped = True
                await finish_then_cancel(
                    self._settle(slot, grant, PaidReply(reason_code="provider_unknown"), stamp)
                )
                raise
            try:
                settled = await finish_then_cancel(self._settle(slot, grant, reply, stamp))
                self._remaining()
            except BaseException:
                self._stopped = True
                raise
            message = settled.message
            if message is not None and not settled.reason_code:
                content = canonical_bytes([message.content, message.tool_calls])
                if contains_credential(content, self.secrets):
                    settled = replace(settled, message=None, reason_code="unsafe")
            self._stopped = settled.reason_code is not None
            return settled

    async def _send(self, slot: str, grant: Claim, prepared: PreparedCall) -> PaidReply:
        from . import agent_budget

        async with self._fresh(slot):
            await agent_budget.verify_grant(
                self.db, self.context, slot, grant, started_at=self.started_at
            )
            route, key, saved = await evaluation_routes.resolve_slot_provider(
                self.db, self.org, self.plan, slot
            )
            if prepared.route != route:
                raise _changed()
        if key:
            self.secrets.add(key)
        self.workspace.verify()
        timeout = self._remaining()
        started = monotonic_ns()
        self._sent.add(slot)
        try:
            reply = await evaluation_send.dispatch(
                self.db,
                self.context,
                slot,
                grant,
                seconds=timeout,
                legacy=lambda: prepared.send(api_key=key, timeout_seconds=timeout),
                call=lambda guard: prepared.send_with(guard, api_key=key, timeout_seconds=timeout),
                key=saved,
                route=route,
            )
        except EvalRunCancelled:
            raise
        except evaluation_send.NotSent as error:
            self._sent.discard(slot)
            outage = error.reason == "gateway_unreachable"
            return PaidReply(
                reason_code="evaluation_interrupted" if outage else "evaluation_changed",
                not_sent=error.reason,
            )
        except Exception:
            reply = None
        elapsed_ms = (monotonic_ns() - started) // 1_000_000
        if not isinstance(reply, PaidReply):
            return PaidReply(reason_code="provider_unknown", duration_ms=elapsed_ms)
        return verified_reply(reply, prepared, elapsed_ms=elapsed_ms)

    async def _settle(
        self, slot: str, grant: Claim, reply: PaidReply, stamp: datetime
    ) -> PaidReply:
        event, evidence, lines = charge(slot, grant.attempt_id, reply, stamp)
        try:
            await bind_org(self.db, self.org.tenant_id, self.org.org_id)
            try:
                result = await reconcile(self.db, grant.attempt_id, evidence, lines)
                conflict = result.effect_state == "conflict"
            except ContractError:
                if not lines:
                    raise
                conflict = True
                await reconcile(self.db, grant.attempt_id, Evidence("unknown", slot))
            if conflict:
                reply = PaidReply(
                    reason_code="provider_unknown",
                    duration_ms=reply.duration_ms,
                    usage_metadata=reply.usage_metadata,
                )
                event, _, _ = charge(slot, grant.attempt_id, reply, stamp)
            await self.db.commit()
        except BaseException:
            await self.db.rollback()
            raise
        if slot in self._sent:
            self.events.append(event)
        return reply
