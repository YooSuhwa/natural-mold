"""Prepared-lease start for owned conversation runs (parent Task 10, I16/I19).

Every chat entry (send/start, edit, regenerate, resume, v3 protocol run.start /
input.respond / fork) and every queue launch reaches ``_run_conversation``.
With ``settings.prepared_run_lease_enabled`` on and one of the four known
stream executors, that worker's :func:`start_owned_run` replaces the legacy
``queued -> running`` transition:

1. capture the run-metrics checkpoint baseline (pre-marker read);
2. ``materialize_prepared_execution``: canonical gateway locks, then the
   ``PreparedRunResolver`` re-resolves the chat config *under those locks*
   (``chat_config_resolver`` with the entry's exact ``checkpoint_id`` so the
   edit/fork seed is preserved), builds/compiles the complete lease, writes
   the marker pair + ``queued -> running``, commits and activates;
3. return an executor that streams the exact lease (``prepared_dispatch``)
   with the pre-marker stream input: frozen converted messages (chat),
   the caller's dict (fork-edit ``Overwrite`` / v3 / queue payload), empty
   messages (regenerate time travel) or ``Command(resume=...)`` (HiTL).

``prepared_run_unsupported:*`` raised by the resolver (before any
reservation) deterministically falls back to the legacy path, logged and
counted in :data:`FALLBACKS`: OpenAI moderation, fallback chains, configured
middleware, memory tools and legacy-compat policies are not leasable yet.
``RUN_NOT_MATERIALIZABLE`` (not queued / authority gone) is classified by the
legacy transition without starting. Before lease reservation the worker can
defer a Room run on temporary authority loss or settle its permission or budget
denial. Other preparation failures are raised as
:class:`PreparedStartError` so the worker durably fails the still-queued row
(the I15 caller contract). The regenerate entry's ``config_transform`` is
reapplied to the locked re-resolution.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app.agent_runtime import prepared_run_inputs
from app.agent_runtime.identity import AgentRunSource
from app.agent_runtime.prepared_child_launch import get_child_launch_ledger
from app.agent_runtime.prepared_run_dispatch import PreparedRunHandle, handle_for
from app.agent_runtime.prepared_run_input_policy import (
    PreparedRunUnsupportedError,
    is_legacy_fallback,
    unsupported,
)
from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
from app.agent_runtime.prepared_run_transaction import (
    RUN_NOT_MATERIALIZABLE,
    PreparedRunTransactionError,
)
from app.agent_runtime.run_error_codes import PREPARED_START_FAILED
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.runtime_config import (
    AgentConfig,
    AssistantGraphConfig,
    BuilderGraphConfig,
    PreparedRunBinding,
    PreparedRunLease,
    WorkflowEditGraphConfig,
)
from app.approvals.tool_modes import UNWATCHED_PATHS
from app.authz.conversation_run_scope import RunExecutionTarget
from app.authz.execution_mode import available
from app.chat_recovery.identity import recovery_runtime_digest
from app.credentials.connection_requirements import offers_stand_in
from app.database import tenant_sessions
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_task_registry import worker_attr
from app.services.prepared_conversation_executor import (
    Executor,
    PreparedRunner,
    prepared_executor,
    prepared_run_root,
    prepared_runner_for,
    stream_shape,
)
from app.services.prepared_run_adapter import (
    PreparedRunRequest,
    PreparedRunResolver,
    ResolveConfig,
    chat_config_resolver,
)
from app.services.prepared_run_decisions import predecided_run
from app.services.room_work_budget import RoomBudgetExceeded

logger = logging.getLogger("app.services.conversation_run_worker")

ConfigTransform = Callable[[AgentConfig], AgentConfig]
Transition = Callable[..., Awaitable[tuple[ConversationRun | None, bool]]]
FALLBACKS: Counter[str] = Counter()


class PreparedStartError(RuntimeError):
    """A prepared start failed before the run started; the row is still queued."""

    code = PREPARED_START_FAILED

    def __init__(self) -> None:
        super().__init__(self.code)


class LegacyFallback(Exception):
    """The run is still untouched and may start the ordinary way."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class OwnedRunInputs:
    cfg: AgentConfig
    user: CurrentUser
    input_payload: Any
    executor_fn: Any
    config_transform: ConfigTransform | None = None
    checkpoint_recovery: bool = False
    moldy_source: str | None = None


@dataclass(frozen=True, slots=True)
class PreparedRunStart:
    run: ConversationRun | None
    started: bool
    executor: Executor | None = None
    run_metrics: RunMetricsAccumulator | None = None
    cfg: AgentConfig | None = None
    binding: PreparedRunBinding | None = None


async def release_unclaimed(start: PreparedRunStart | None) -> None:
    """Close an activated lease the stream never claimed (idempotent).

    Between activation and the executor's dispatch claim the worker still
    awaits audit/heartbeat/metrics work; a failure or cancellation there must
    not leave a live lease behind. A dispatched lease is already terminalized
    by ``prepared_dispatch``; this is then a no-op.
    """

    if start is None or start.binding is None:
        return
    run_id = start.binding.run_id
    get_child_launch_ledger().terminalize(run_id)
    await get_prepared_run_registry().terminalize(run_id)


def lease_output_dir(start: PreparedRunStart | None) -> Path | None:
    """The lease-routed ``/conversations/<thread_id>`` output dir (artifact index, M1)."""

    if start is None or start.binding is None:
        return None
    return prepared_run_root() / str(start.binding.run_id) / "output"


async def remove_lease_run_root(start: PreparedRunStart | None) -> None:
    """Remove the run's scratch/output root after terminalization (best effort, M1).

    Artifacts were already copied into artifact storage by the recorder.
    """

    if start is None or start.binding is None:
        return
    from app.services.prepared_lease_cleanup import remove_run_root

    await remove_run_root(prepared_run_root() / str(start.binding.run_id))


def _resolve_config(inputs: OwnedRunInputs) -> ResolveConfig:
    cfg, transform = inputs.cfg, inputs.config_transform
    base = chat_config_resolver(inputs.user, cfg.org_context, checkpoint_id=cfg.checkpoint_id)
    if transform is None:
        return base

    async def resolve(db: Any, run: ConversationRun) -> AgentConfig:
        return transform(await base(db, run))

    return resolve


async def start_owned_run(
    target: RunExecutionTarget,
    inputs: OwnedRunInputs,
    *,
    worker_instance_id: str,
    started_at: float,
    transition: Transition,
) -> PreparedRunStart:
    """Start through the prepared lease when enabled, else the legacy transition."""

    required = inputs.cfg.independent_job
    runner = (
        None
        if isinstance(
            inputs.cfg, BuilderGraphConfig | AssistantGraphConfig | WorkflowEditGraphConfig
        )
        else prepared_runner_for(inputs.executor_fn, required=required)
    )
    if required and runner is None:
        raise PreparedStartError from AppError(
            "independent_job_unsupported", "독립 작업 실행 경로를 사용할 수 없습니다", status=409
        )
    reason: str | None = "graph_or_disabled" if runner is None else None
    split = False
    if runner is not None and not required:
        from app.team.offers import split_candidate

        split = bool(
            not runner.resume
            and runner.langgraph
            and not inputs.config_transform
            and not offers_stand_in(inputs.cfg.connection_skipped)
            and await split_candidate(target.run_id, inputs.cfg)
        )
        cfg = inputs.cfg
        if (
            cfg.run_path in UNWATCHED_PATHS
            or not split
            and inputs.checkpoint_recovery
            and recovery_runtime_digest(cfg) is not None
        ):
            reason = "unattended" if cfg.run_path in UNWATCHED_PATHS else "checkpoint_recovery"
            runner = None
        elif cfg.run_path == "chat" and (
            (cfg.past_conversations and not split)
            or cfg.async_subagents
            or cfg.conversation_messages
            or cfg.workflow_tools
        ):
            reason = "live_chat_tools"
            FALLBACKS[reason] += 1
            runner = None
    if runner is not None:
        try:
            start = await _start_prepared(
                target, inputs, runner, worker_instance_id, started_at, transition, split=split
            )
        except LegacyFallback as fallback:
            start, reason = None, fallback.reason
        except (AppError, RoomBudgetExceeded) as error:
            if inputs.cfg.room_execution is not None:
                raise
            raise PreparedStartError from error
        except PreparedStartError:
            raise
        except Exception as error:
            raise PreparedStartError from error
        if start is not None:
            if start.binding is not None:
                await _note_path(target, "lease")
            return start
    run, started = await transition(target, worker_instance_id=worker_instance_id)
    if started:
        await _note_path(target, "ordinary", reason)
    return PreparedRunStart(run, started)


async def _note_path(
    target: RunExecutionTarget, path: Literal["lease", "ordinary"], reason: str | None = None
) -> None:
    from app.services.run_llm_path import record_llm_path

    sessions = tenant_sessions(target.conversation.context, maker=worker_attr("async_session"))
    await record_llm_path(sessions, target.run_id, path, reason)


def _continues_a_run_with_receipts(cfg: AgentConfig) -> bool:
    """A run that continues a goal keeps no receipts, but is sent what the user's runs are."""
    return cfg.goal_followup and available(cfg.org_context.tenant_id, cfg.org_context.org_id)


async def _start_prepared(
    target: RunExecutionTarget,
    inputs: OwnedRunInputs,
    runner: PreparedRunner,
    worker_instance_id: str,
    started_at: float,
    transition: Transition,
    *,
    split: bool = False,
) -> PreparedRunStart:
    from app.services.agent_execution_runtime import (
        RuntimeOwnershipRequest,
        materialize_prepared_execution,
    )

    conversation = target.conversation
    history, stream_input = stream_shape(runner, inputs.input_payload)
    metrics = await worker_attr("_prepare_run_metrics")(
        conversation_id=conversation.conversation_id,
        cfg=inputs.cfg,
        started_at=started_at,
        moldy_source=inputs.moldy_source,
    )
    resolver = PreparedRunResolver(
        PreparedRunRequest(
            context=conversation.context,
            resolve_config=_resolve_config(inputs),
            run_root_base=prepared_run_root(),
            messages_history=history,
            team_split=split,
        )
    )
    locked: list[ConversationRun] = []
    handles: list[tuple[PreparedRunHandle, frozenset[str]]] = []

    async def prepare(db: Any, run: ConversationRun) -> Any:
        from app.services.conversation_goal_worker import automatic_run_can_start

        if not await automatic_run_can_start(db, run, conversation.context):
            raise PreparedRunTransactionError(RUN_NOT_MATERIALIZABLE)
        if (
            not split
            and (run.execution_contract_version or _continues_a_run_with_receipts(inputs.cfg))
            and (
                inputs.cfg.tools_config
                or inputs.cfg.subagents_config
                or inputs.cfg.agent_skills
                or offers_stand_in(inputs.cfg.connection_skipped)
            )
        ):
            raise unsupported("execution_receipt")
        if runner.resume and inputs.cfg.output_schema is not None:
            raise unsupported("workflow_resume_schema")
        prepared = await resolver(db, run)
        if split and (
            run.execution_contract_version != 1
            or not any(t.name == "start_team_task" for t in prepared.tools)
        ):
            from app.agent_runtime.prepared_run_support import OnceCloser

            transient = OnceCloser()
            for closer in prepared.transient_closers:
                transient.add(closer)
            await transient()
            raise unsupported("execution_receipt")
        locked.append(run)
        return prepared

    async def schedule(lease: PreparedRunLease) -> None:
        handles.append((handle_for(lease), lease.secret_values))

    request = RuntimeOwnershipRequest(
        target.run_id,
        conversation.conversation_id,
        conversation.agent_id,
        conversation.context,
        independent_job=inputs.cfg.independent_job,
    )
    context = conversation.context
    try:
        from app.authz.room_execution_context import RoomExecutionContext

        async with predecided_run(
            context,
            conversation.agent_id,
            source=context.root_source
            if isinstance(context, RoomExecutionContext)
            else AgentRunSource.CHAT,
            caller_user_id=context.human_caller
            if isinstance(context, RoomExecutionContext)
            else context.user_id,
        ):
            await materialize_prepared_execution(
                request,
                prepare_inputs=prepare,
                schedule=schedule,
                seams=prepared_run_inputs.materializer_seams(),
            )
    except (AppError, RoomBudgetExceeded) as error:
        if locked:
            raise PreparedStartError from error
        raise
    except PreparedRunUnsupportedError as error:
        if inputs.cfg.independent_job:
            logger.info(
                "unsupported independent work run_id=%s reason=%s", target.run_id, error.reason
            )
            raise AppError(
                "independent_job_unsupported",
                "독립 작업에 지원되지 않는 실행 설정입니다",
                status=409,
            ) from error
        if locked or not is_legacy_fallback(error.reason):
            raise
        FALLBACKS[error.reason] += 1
        logger.info("prepared run fallback run_id=%s reason=%s", target.run_id, error.code)
        raise LegacyFallback(error.reason) from error
    except PreparedRunTransactionError as error:
        if error.code != RUN_NOT_MATERIALIZABLE:
            raise
        run, _ = await transition(target, worker_instance_id=worker_instance_id, start=False)
        return PreparedRunStart(run, started=False)
    ((handle, secrets),) = handles
    metadata = resolver.execution_cfg or inputs.cfg
    worker_cfg = copy(metadata)
    worker_cfg.secret_values = set(secrets) | inputs.cfg.secret_values
    executor = prepared_executor(runner, handle, stream_input, metadata, worker_instance_id)
    return PreparedRunStart(
        locked[0],
        started=True,
        executor=executor,
        run_metrics=metrics,
        cfg=worker_cfg,
        binding=handle.binding,
    )
