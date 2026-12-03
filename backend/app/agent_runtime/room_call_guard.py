"""Reauthorize a room actor at actual model and tool dispatch, including compaction."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Protocol, Self
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware
from langchain_core.callbacks import BaseCallbackHandler, BaseCallbackManager
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.tools import BaseTool
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.stream_retry_policy import stop_room_dispatch_retry
from app.database import tenant_session

if TYPE_CHECKING:
    from app.agent_runtime.room_credentials import RoomActorPolicy
    from app.agent_runtime.runtime_config import AgentConfig
    from app.authz.room_execution_context import RoomExecutionContext


class _AuxiliaryRoute(Protocol):
    async def recheck(
        self,
        db: AsyncSession,
        context: RoomExecutionContext,
        actor: RoomActorPolicy,
        model_id: UUID | None,
    ) -> None: ...


def _room_message_tokens(
    messages: Sequence[BaseMessage], tools: list[BaseTool | dict[str, Any]] | None = None
) -> int:
    return count_tokens_approximately(messages, tools=tools, use_usage_metadata_scaling=True)


def _room_text_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _room_token_ids(text: str) -> list[int]:
    raise PermissionError("room_provider_tokenization_unavailable")


class _RoomCallback(BaseCallbackHandler):
    # bind_tools may deep-copy its Pydantic model. Both listeners must retain the
    # same process-local decision store and actor across all bindings of that model.
    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self


class _ProviderAdmission(_RoomCallback):
    run_inline = True
    raise_error = True

    def __init__(
        self,
        guard: RoomCallGuard,
        model_id: UUID | None,
        auxiliary_model: _AuxiliaryRoute | None = None,
    ) -> None:
        self.guard = guard
        self.model_id = model_id
        self.auxiliary_model = auxiliary_model
        self.decisions: ContextVar[dict[UUID, Exception | None] | None] = ContextVar(
            "room_model_admissions", default=None
        )

    async def on_chat_model_start(self, *_args: Any, run_id: UUID, **_kwargs: Any) -> None:
        # A sync caller runs pending async callbacks in a copied context *after*
        # denial. Its callback must never put a reusable decision in the caller.
        decisions = dict(self.decisions.get() or {})
        self.decisions.set(decisions)
        try:
            if self.auxiliary_model is None:
                await self.guard.verify(before_model=True, model_id=self.model_id)
            else:
                await self.guard.verify(
                    before_model=True, model_id=self.model_id, auxiliary_model=self.auxiliary_model
                )
        except Exception as exc:  # noqa: BLE001 - the witness re-raises the original denial
            stop_room_dispatch_retry(exc)
            decisions[run_id] = exc
        else:
            decisions[run_id] = None


class _RequireAsyncAdmission(_RoomCallback):
    # The sync LangChain callback manager logs async errors and continues. Its sync
    # callbacks run before those coroutines. Only an already-admitted async send passes.
    # LangChain awaits all inline callbacks first, then schedules its other listeners
    # together. Raising here also lets it dispose of every queued tracing coroutine.
    run_inline = False
    raise_error = True

    def __init__(self, admission: _ProviderAdmission) -> None:
        self.admission = admission

    def on_chat_model_start(self, *_args: Any, run_id: UUID, **_kwargs: Any) -> None:
        decisions = self.admission.decisions.get()
        if decisions is None or run_id not in decisions:
            raise PermissionError("room_model_requires_async_admission")
        error = decisions.pop(run_id)
        if error is not None:
            raise error


@asynccontextmanager
async def _dispatch_session(context: RoomExecutionContext) -> AsyncIterator[AsyncSession]:
    try:
        async with tenant_session(context) as db:
            yield db
    except Exception as exc:
        stop_room_dispatch_retry(exc)
        raise


class RoomCallGuard(AgentMiddleware):
    def __init__(self, context: RoomExecutionContext, policy: RoomActorPolicy) -> None:
        self.context = context
        self.policy = policy

    @classmethod
    def for_config(cls, cfg: AgentConfig) -> RoomCallGuard | None:
        room = cfg.room_execution
        if room is None:
            return None
        from app.agent_runtime.room_credentials import room_actor_policy

        return cls(room, room_actor_policy(cfg))

    async def verify(
        self,
        *,
        before_model: bool = False,
        before_tool: bool = False,
        model_id: UUID | None = None,
        auxiliary_model: _AuxiliaryRoute | None = None,
        unmetered: bool = False,
    ) -> None:
        from app.agent_runtime.room_credentials import recheck_room_actor
        from app.authz.organization_execution_gateway import acquire_execution_proof
        from app.authz.room_execution_scope import recheck_room_execution

        # Release the tenant connection and transaction before the model or tool runs.
        async with _dispatch_session(self.context) as db:
            await recheck_room_execution(
                db,
                self.context,
                before_model=before_model,
                before_tool=before_tool,
                model_id=model_id,
            )
            await recheck_room_actor(db, self.context, self.policy)
            if auxiliary_model is not None:
                await auxiliary_model.recheck(db, self.context, self.policy, model_id)
            if before_model:
                from app.conversation_gate.room_model_materials import recheck_material_bytes

                await recheck_material_bytes(db, self.context)
            await acquire_execution_proof(db, self.context)
            from app.agent_runtime.room_clock_approval import recheck_locked_clock
            from app.services.room_run_news_selection import recheck_locked_news

            await recheck_locked_clock(db, self.context, self.policy.tools)
            await recheck_locked_news(db, self.context, self.policy.tools)
            if before_model:
                from app.conversation_gate.room_model_materials import recheck_locked_materials

                await recheck_locked_materials(db, self.context)
            if unmetered:
                from app.tenancy.room_usage_markers import record_unmetered_room_call

                if not before_model or self.context.run_id is None:
                    raise PermissionError("room_model_requires_physical_run")
                # The provider can charge even after a timeout. Commit the missing-usage
                # marker under the same room proof before its one authorized HTTP send.
                await record_unmetered_room_call(
                    db,
                    run_id=self.context.run_id,
                    room_id=self.context.room_id,
                    assignment_id=self.context.assignment_id,
                    request_id=self.context.request_id,
                )
                await db.commit()
            elif before_model and auxiliary_model is None:
                from app.conversation_gate.room_model_supplements import reserve_locked_supplements

                if await reserve_locked_supplements(db, self.context):
                    await db.commit()

    def model(
        self,
        model: BaseChatModel,
        model_id: UUID | None,
        *,
        auxiliary_model: _AuxiliaryRoute | None = None,
    ) -> BaseChatModel:
        # Copy callbacks onto this run's client view. The shared provider client,
        # underlying SDK class, profile, tool binding and existing tracers stay intact.
        admission = _ProviderAdmission(self, model_id, auxiliary_model)
        witness = _RequireAsyncAdmission(admission)
        callbacks = model.callbacks
        if isinstance(callbacks, BaseCallbackManager):
            callbacks = callbacks.copy()
            callbacks.add_handler(admission, inherit=False)
            callbacks.add_handler(witness, inherit=False)
        else:
            callbacks = [*(callbacks or []), admission, witness]
        # Some SDK counters send the supplied messages to a remote endpoint, and
        # token ID lookup can download a tokenizer. Room context edits use local estimates.
        return model.model_copy(
            update={
                "callbacks": callbacks,
                "metadata": {**(model.metadata or {}), "moldy_room_model_id": str(model_id)}
                if model_id is not None
                else model.metadata,
                "get_num_tokens_from_messages": _room_message_tokens,
                "get_num_tokens": _room_text_tokens,
                "get_token_ids": _room_token_ids,
            }
        )

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        await self.verify()
        return await handler(request)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        await self.verify(before_tool=True)
        return await handler(request)

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        raise PermissionError("room_model_requires_async_admission")

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        raise PermissionError("room_tool_requires_async_admission")


def room_candidate(
    guard: RoomCallGuard, cfg: AgentConfig, candidate: BaseChatModel, *, index: int
) -> BaseChatModel:
    ids = [cfg.model_id, *(item.get("model_id") for item in cfg.model_fallback_chain or ())]
    value = ids[index] if 0 <= index < len(ids) else None
    return guard.model(candidate, UUID(str(value)) if value else None)


def guard_room_children(
    middleware: Sequence[Any], children: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    root = next((item for item in middleware if isinstance(item, RoomCallGuard)), None)
    if root is None:
        return children
    guarded = []
    for spec in children:
        if "runnable" in spec or "graph_id" in spec:
            # Only the prepared compiler proves dispatch authority for opaque children.
            raise PermissionError("room_child_authority_unavailable")
        stack = list(spec.get("middleware") or ())
        child = next((item for item in stack if isinstance(item, RoomCallGuard)), None)
        if child is None and spec.get("name") != "general-purpose":
            raise PermissionError("room_child_authority_unavailable")
        guarded.append({**spec, "middleware": [*stack, root] if child is None else stack})
    return guarded
