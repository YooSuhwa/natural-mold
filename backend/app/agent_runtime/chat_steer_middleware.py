"""Deliver accepted chat steers at a root model boundary in the owning run."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NotRequired
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import (
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
    PrivateStateAttr,
    hook_config,
)
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.config import get_config
from langgraph.runtime import Runtime
from sqlalchemy.exc import SQLAlchemyError

from app.agent_runtime.attachment_inputs import ATTACHMENT_REFS_KEY
from app.agent_runtime.chat_steer_checkpoint import confirmed_steer_ids
from app.agent_runtime.chat_steer_model_delivery import (
    SteerReceipt,
    observe_model_delivery,
    run_receipt,
    steer_context_message_id,
    steer_message_id,
)
from app.agent_runtime.message_utils import content_to_text
from app.agent_runtime.model_input_receipt import text_digest
from app.agent_runtime.prepared_run_write_capability import (
    PreparedRunWriteCapability,
    RunWriteBinding,
    RunWriteCapabilityDeniedError,
)
from app.chat_recovery.steer_delivery import record_recoverable_steer_stage, seal_steer_dispatch
from app.config import settings
from app.conversation_runs.sources import AGENT_SOURCES
from app.database import SessionTenant, tenant_session
from app.guardrails.checkpoint_input import protect_checkpoint_input
from app.schemas.conversation_graph_input import (
    INBOX_INPUT_MARKER,
    STEER_INPUT_MARKER,
    STEER_POSITION,
    STEER_RECEIPTS_CHANNEL,
)

if TYPE_CHECKING:
    from app.agent_runtime.chat_steer_protocol import ChatSteerStore
    from app.agent_runtime.runtime_config import AgentConfig

logger = logging.getLogger(__name__)


class RunSteerState(AgentState[Any]):
    moldy_run_steer_receipts: NotRequired[Annotated[SteerReceipt, PrivateStateAttr]]


@dataclass(frozen=True, slots=True)
class _Run:
    conversation_id: UUID
    run_id: UUID
    tenant_id: UUID
    saver: BaseCheckpointSaver


def tool_results_complete(messages: Sequence[BaseMessage]) -> bool:
    """Never insert a user message between sibling tool calls and their results."""
    answered: set[str] = set()
    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            answered.add(message.tool_call_id)
        elif isinstance(message, AIMessage):
            return all(call.get("id") in answered for call in message.tool_calls)
    return True


def _root_run() -> _Run | None:
    config = get_config().get("configurable", {})
    namespace = config.get("checkpoint_ns")
    saver = config.get("__pregel_checkpointer")
    if (
        not isinstance(namespace, str)
        or "|" in namespace
        or not isinstance(saver, BaseCheckpointSaver)
    ):
        return None
    try:
        return _Run(
            UUID(str(config["thread_id"])),
            UUID(str(config["moldy_run_id"])),
            UUID(str(config["moldy_tenant_id"])),
            saver,
        )
    except (KeyError, ValueError):
        return None


class RunSteerMiddleware(AgentMiddleware[RunSteerState]):
    state_schema = RunSteerState

    def __init__(
        self,
        store: ChatSteerStore,
        capability: PreparedRunWriteCapability | None = None,
        *,
        config: AgentConfig | None = None,
    ) -> None:
        super().__init__()
        self._store = store
        self._config = config
        self._capability = capability
        self._confirmed: set[UUID] = set()

    def _bound_run(self) -> _Run | None:
        run = _root_run()
        if run is not None and self._capability is not None:
            self._capability.require_run(run.run_id)
            self._capability.require_conversation(run.conversation_id)
            if self._capability.binding.tenant_id != run.tenant_id:
                raise RunWriteCapabilityDeniedError("tenant")
        return run

    async def _stage(self, run: _Run, state: RunSteerState) -> dict[str, Any] | None:
        """Claim what is waiting for this run and hand it to the graph as user messages."""
        receipt = run_receipt(state.get("moldy_run_steer_receipts"), run.run_id)
        if receipt is None:
            return None
        seen = [UUID(raw) for raw in receipt["ids"]]
        try:
            async with tenant_session(SessionTenant(run.tenant_id)) as db:
                rows = await self._store.claim(
                    db,
                    conversation_id=run.conversation_id,
                    run_id=run.run_id,
                    checkpointed_ids=seen,
                    attachments_ready=self._config is None
                    or self._config.attachment_inputs is not None,
                )
                position: dict[str, str | int | None] = {"message_id": None, "offset": 0}
                if rows:
                    for previous in reversed(state["messages"]):
                        if isinstance(previous, AIMessage):
                            position = {
                                "message_id": previous.id,
                                "offset": len(content_to_text(previous.content)),
                            }
                            break
                        if isinstance(
                            previous, HumanMessage
                        ) and not previous.response_metadata.get(STEER_INPUT_MARKER):
                            break
                ids = {row.id: steer_message_id(row.id) for row in rows}
                extras = (
                    await self._store.stage(
                        db,
                        rows,
                        run_id=run.run_id,
                        conversation_id=run.conversation_id,
                        model_id=self._config.model_id if self._config is not None else None,
                        message_ids=ids,
                    )
                    if any(row.attachment_ids or row.resource_context for row in rows)
                    else {}
                )
                messages = []
                for row in rows:
                    marker = {STEER_INPUT_MARKER: True, STEER_POSITION: position}
                    staged = extras.get(row.id)
                    if staged is not None and staged.context_text:
                        messages.append(
                            HumanMessage(
                                content=staged.context_text,
                                id=steer_context_message_id(row.id),
                                response_metadata=marker,
                            )
                        )
                    messages.append(
                        HumanMessage(
                            content=row.text,
                            id=ids[row.id],
                            additional_kwargs=(
                                {ATTACHMENT_REFS_KEY: staged.refs}
                                if staged is not None and staged.refs
                                else {}
                            ),
                            response_metadata={
                                **marker,
                                **(
                                    {INBOX_INPUT_MARKER: True}
                                    if row.source in AGENT_SOURCES
                                    else {}
                                ),
                            },
                        )
                    )
                receipt["staged"].update({str(row.id): text_digest(row.text) for row in rows})
                await record_recoverable_steer_stage(db, run.run_id, rows, extras)
                await db.commit()
        except SQLAlchemyError:
            logger.warning("Chat steer claim failed for run %s", run.run_id, exc_info=True)
            return None
        if not messages:
            return None
        if self._config is not None:
            messages = [
                (await protect_checkpoint_input(self._config, [message], str(run.run_id)))[0]
                for message in messages
            ]
        return {
            "messages": messages,
            STEER_RECEIPTS_CHANNEL: receipt,
        }

    async def abefore_model(self, state: RunSteerState, runtime: Runtime) -> dict[str, Any] | None:
        run = self._bound_run()
        if run is None or not tool_results_complete(state["messages"]):
            return None
        return await self._stage(run, state)

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | ExtendedModelResponse:
        run = self._bound_run()
        if run is None:
            return await handler(request)
        receipt = run_receipt(request.state.get(STEER_RECEIPTS_CHANNEL), run.run_id)
        if not receipt or not receipt["staged"]:
            return await handler(request)
        staged_message_ids = {steer_message_id(UUID(raw)) for raw in receipt["staged"]}
        verify = getattr(self._store, "verify_dispatch", None)
        if verify is not None:
            visible = {
                message.id: text_digest(message.content)
                for message in request.state["messages"]
                if isinstance(message, HumanMessage)
                and message.id in staged_message_ids
                and isinstance(message.content, str)
            }
            async with tenant_session(SessionTenant(run.tenant_id)) as db:
                await verify(
                    db,
                    conversation_id=run.conversation_id,
                    run_id=run.run_id,
                    staged={
                        UUID(raw): (digest, visible.get(steer_message_id(UUID(raw))))
                        for raw, digest in receipt["staged"].items()
                    },
                )
        if any(
            message.id in staged_message_ids and ATTACHMENT_REFS_KEY in message.additional_kwargs
            for message in request.state["messages"]
        ):
            await seal_steer_dispatch(run.run_id, receipt["staged"].keys())
        return await observe_model_delivery(request, handler, receipt)

    async def aafter_model(self, state: RunSteerState, runtime: Runtime) -> None:
        run = self._bound_run()
        if run is None:
            return
        receipt = run_receipt(state.get("moldy_run_steer_receipts"), run.run_id)
        if not receipt:
            return
        outstanding = {UUID(raw) for raw in receipt["ids"]}.difference(self._confirmed)
        if outstanding:
            await self._confirm(run, outstanding)

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(self, state: RunSteerState, runtime: Runtime) -> dict[str, Any] | None:
        """An answer is final only once nothing is waiting for the run that wrote it.

        The model answered without asking for a tool, so the run is about to end. What the
        user sent while that answer was being written goes back to the model in this run;
        what arrives after the run has ended becomes the next input (rollover).

        This runs after every ``after_model`` hook has seen the answer (moderation, call
        limits, output redaction), and as the first ``after_agent`` hook because this
        middleware is listed last: the others run once the agent really ends.
        """
        run = self._bound_run()
        last = state["messages"][-1] if state["messages"] else None
        if run is None or not isinstance(last, AIMessage) or last.tool_calls:
            return None
        staged = await self._stage(run, state)
        return {**staged, "jump_to": "model"} if staged else None

    async def _confirm(self, run: _Run, outstanding: Collection[UUID]) -> None:
        proven = await confirmed_steer_ids(
            run.conversation_id,
            run.run_id,
            outstanding,
            saver=run.saver,
            tenant_id=run.tenant_id,
        )
        if not proven:
            return
        try:
            async with tenant_session(SessionTenant(run.tenant_id)) as db:
                await self._store.confirm(
                    db, conversation_id=run.conversation_id, run_id=run.run_id, steer_ids=proven
                )
                await db.commit()
        except SQLAlchemyError:
            logger.warning("Chat steer acknowledgment failed for run %s", run.run_id, exc_info=True)
            return
        self._confirmed.update(proven)


def root_steer_middleware(
    cfg: AgentConfig,
    *,
    run_id: str | None,
    is_trigger_mode: bool,
    prepared_output_root: Path | None = None,
) -> tuple[RunSteerMiddleware, ...]:
    if (
        (settings.chat_steer_enabled or settings.inbox_agent_sources_enabled)
        and cfg.room_execution is None
        and cfg.steer_store is not None
        and run_id is not None
        and cfg.run_path == "chat"
        and cfg.runtime_profile == "standard"
        and not is_trigger_mode
    ):
        capability = None
        if prepared_output_root is not None:
            capability = PreparedRunWriteCapability(
                RunWriteBinding(
                    run_id=UUID(run_id),
                    conversation_id=UUID(str(cfg.thread_id)),
                    user_id=cfg.org_context.user_id,
                    org_id=cfg.org_context.org_id,
                    tenant_id=cfg.org_context.tenant_id,
                    output_root=prepared_output_root,
                )
            )
        return (RunSteerMiddleware(cfg.steer_store, capability, config=cfg),)
    return ()
