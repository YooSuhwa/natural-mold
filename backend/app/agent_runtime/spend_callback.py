"""Count completed physical model calls, never messages replayed from checkpoints."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid5

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs

from app.agent_runtime.protocol_usage_normalization import usage_candidate_from_mapping
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.runtime_config import AgentConfig, SpendModel
from app.hooks.base import HookContext, ModelCharge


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

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        child = self.models.pop(run_id, None)
        rates = (child.input_rate, child.output_rate) if child else self.rates
        for index, generations in enumerate(response.generations):
            if not generations or not isinstance(generations[0], ChatGeneration):
                continue
            # Match only a configured participant. Never accept prices or IDs from tool args.
            for call in getattr(generations[0].message, "tool_calls", ()):
                if call["name"] == "task" and call.get("id"):
                    name = call["args"].get("subagent_type")
                    if isinstance(name, str) and name in self.children:
                        self.tasks[call["id"]] = self.children[name]
            usage = usage_candidate_from_mapping(
                {
                    "usage_metadata": getattr(generations[0].message, "usage_metadata", None),
                    "response_metadata": generations[0].message.response_metadata,
                },
                bounded_usage=True,
                cost_per_input_token=rates[0],
                cost_per_output_token=rates[1],
            )
            if usage is not None:
                # LangChain assigns a distinct UUID to each LLM call, including child calls.
                key = uuid5(run_id, f"moldy/spend/{index}")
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
                    self.metrics.record_charge(charge)
                if isinstance(self.sink, PreparedUsage):
                    await self.sink.preserve(charge)
                elif self.ctx is not None and self.ctx.record_charge is not None:
                    await self.ctx.record_charge(charge)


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
