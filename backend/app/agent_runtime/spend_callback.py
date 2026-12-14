"""Count completed physical model calls, never messages replayed from checkpoints."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid5

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, GenerationChunk, LLMResult
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs

from app.agent_runtime.protocol_usage_normalization import (
    UsageCandidate,
    usage_candidate_from_mapping,
)
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.runtime_config import AgentConfig, SpendModel
from app.hooks.base import HookContext, ModelCharge

logger = logging.getLogger(__name__)


def _event(run_id: UUID, index: int = 0) -> UUID:
    return uuid5(run_id, f"moldy/spend/{index}")


def _finished(generation: ChatGeneration) -> bool:
    return bool(
        (generation.generation_info or {}).get("finish_reason")
        or generation.message.response_metadata.get("finish_reason")
    )


def _reports(source: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    if not source:
        return []
    return [
        value
        for value in (source.get("token_usage"), source.get("usage"), source)
        if isinstance(value, Mapping)
    ]


def _reported_usage(
    generation: ChatGeneration | None,
    output: Mapping[str, Any] | None,
    rates: tuple[float | None, float | None],
) -> UsageCandidate | None:
    # These are alternative representations of the same receipt, never additive.
    sources: list[Mapping[str, Any]] = []
    if generation is not None:
        message = generation.message
        sources.append({"usage_metadata": getattr(message, "usage_metadata", None)})
        sources.extend(_reports(message.response_metadata))
        sources.extend(_reports(generation.generation_info))
    sources.extend(_reports(output))
    for source in sources:
        usage = usage_candidate_from_mapping(
            {"usage": source} if "usage_metadata" not in source else source,
            bounded_usage=True,
            cost_per_input_token=rates[0],
            cost_per_output_token=rates[1],
        )
        if usage is not None:
            return usage
    return None


class PreparedUsage(dict[str, Any]):
    """A lease-bound sink for measurements with no database write capability."""

    def __init__(self, preserve: Callable[[ModelCharge], Awaitable[None]]) -> None:
        super().__init__()
        self.preserve = preserve


class SpendCallback(AsyncCallbackHandler):
    run_inline = True

    def __init__(
        self,
        cfg: AgentConfig,
        sink: dict[str, Any],
        metrics: RunMetricsAccumulator | None = None,
        *,
        ctx: HookContext | None = None,
    ) -> None:
        self.ctx = ctx
        self.finished: set[UUID] = set()
        self.rates = cfg.stream_token_rates
        self.sink = sink
        self.metrics = metrics
        try:
            self.root_model = UUID(str(cfg.model_id)) if cfg.model_id else None
        except ValueError:
            self.root_model = None
        self.children = dict(cfg.child_spend_models)
        self.tasks: dict[str, SpendModel] = {}
        self.models: dict[UUID, SpendModel] = {}

    async def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[Any]],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        meta = metadata or {}
        child = self.tasks.get(meta.get("lc_subagent_tool_call_id", "")) or self.children.get(
            meta.get("lc_agent_name", "")
        )
        if child is not None:
            self.models[run_id] = child

        for index in range(max(1, len(messages))):
            logger.info("spend attempt event_id=%s state=started", _event(run_id, index))

    async def on_stream_event(
        self, event: Mapping[str, Any], *, run_id: UUID, **kwargs: Any
    ) -> None:
        # v3 emits a single cumulative receipt. Do not read checkpoint values.
        if event.get("event") == "message-finish":
            await self._record(run_id, 0, None, {"usage": event.get("usage")})

    async def on_llm_new_token(
        self,
        token: str | list[str | dict[str, Any]],
        *,
        chunk: GenerationChunk | ChatGenerationChunk | None = None,
        run_id: UUID,
        **kwargs: Any,
    ) -> None:
        if not isinstance(chunk, ChatGenerationChunk):
            return
        # Chat Completions can send the usage-only frame after the last choice,
        # then disconnect before [DONE]. Never settle an incremental token delta.
        if _finished(chunk):
            self.finished.add(run_id)
            # Some providers attach a final total to the last choice itself.
            await self._record(run_id, 0, chunk, None)
        elif run_id in self.finished and not chunk.message.content:
            await self._record(run_id, 0, chunk, None)

    async def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        response = kwargs.get("response")
        if isinstance(response, LLMResult) and len(response.generations) <= 1:
            # An error response may contain partial generations. Only a provider
            # total or a finished choice can establish the final usage.
            generation = None
            if response.generations and response.generations[0]:
                first = response.generations[0][0]
                if isinstance(first, ChatGeneration) and (
                    run_id in self.finished or _finished(first)
                ):
                    generation = first
            await self._record(run_id, 0, generation, response.llm_output)
        self._finish(run_id, "cancelled" if isinstance(error, asyncio.CancelledError) else "error")

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        output = response.llm_output if len(response.generations) <= 1 else None
        if not response.generations:
            await self._record(run_id, 0, None, output)
        for index, generations in enumerate(response.generations):
            if not generations or not isinstance(generations[0], ChatGeneration):
                await self._record(run_id, index, None, output)
                continue
            # Match only a configured participant. Never accept prices or IDs from tool args.
            for call in getattr(generations[0].message, "tool_calls", ()):
                if call["name"] == "task" and call.get("id"):
                    name = call["args"].get("subagent_type")
                    if isinstance(name, str) and name in self.children:
                        self.tasks[call["id"]] = self.children[name]
            await self._record(run_id, index, generations[0], output)
        self._finish(run_id, "unreported", len(response.generations))

    def _finish(self, run_id: UUID, state: str, count: int = 1) -> None:
        self.finished.discard(run_id)
        self.models.pop(run_id, None)
        for index in range(max(count, 1)):
            key = _event(run_id, index)
            if key not in self.sink.get("_model_charges", {}):
                logger.warning("spend attempt event_id=%s state=%s", key, state)
                if self.metrics is not None:
                    self.metrics.mark_usage_incomplete()

    async def _record(
        self,
        run_id: UUID,
        index: int,
        generation: ChatGeneration | None,
        output: Mapping[str, Any] | None,
    ) -> None:
        key = _event(run_id, index)
        if key in self.sink.get("_model_charges", {}):
            return
        child = self.models.get(run_id)
        rates = (child.input_rate, child.output_rate) if child else self.rates
        usage = _reported_usage(generation, output, rates)
        if usage is None:
            return
        charge = ModelCharge(
            key,
            usage["prompt_tokens"],
            usage["completion_tokens"],
            usage["estimated_cost"],
            child.model_id if child else self.root_model,
            datetime.now(UTC).date(),
        )
        self.sink.setdefault("_model_charges", {})[key] = charge
        if self.metrics is not None:
            self.metrics.record_charge(charge, usage)
        if isinstance(self.sink, PreparedUsage):
            await self.sink.preserve(charge)
        elif self.ctx is not None and self.ctx.record_charge is not None:
            await self.ctx.record_charge(charge)
        logger.info("spend attempt event_id=%s state=measured", key)


def capture_spend(
    config: dict[str, Any],
    cfg: AgentConfig,
    sink: dict[str, Any],
    metrics: RunMetricsAccumulator | None = None,
    *,
    ctx: HookContext | None = None,
) -> dict[str, Any]:
    callbacks = merge_configs(
        cast(RunnableConfig, {"callbacks": config.get("callbacks")}),
        {"callbacks": [SpendCallback(cfg, sink, metrics, ctx=ctx)]},
    ).get("callbacks")
    return {**config, "callbacks": callbacks}
