"""When Moldy summarizes a long chat, and how the summary is written.

Deep Agents changes its own defaults in patch releases, which would change every agent's
cost and memory without a decision here. 0.7.56 stopped shortening old tool arguments and
began to write summaries through the agent's own model call. In Moldy that call carries the
chat's checks, budgets, attachments and progress events, so a summary would be checked and
shown as an answer. ``tests/agent_runtime/test_summarization_defaults.py`` pins the values.
"""

from __future__ import annotations

from typing import Any, TypedDict

from deepagents.backends import BackendProtocol
from deepagents.middleware.summarization import SummarizationMiddleware, TruncateArgsSettings
from langchain.agents.middleware.summarization import ContextSize
from langchain_core.language_models import BaseChatModel


class SummarizationDefaults(TypedDict):
    trigger: ContextSize
    keep: ContextSize
    truncate_args_settings: TruncateArgsSettings
    reuse_agent_prompt: bool


def compute_summarization_defaults(model: BaseChatModel) -> SummarizationDefaults:
    """Shares of the model's window when it is known, else fixed counts."""
    profile: Any = model.profile
    if isinstance(profile, dict) and isinstance(profile.get("max_input_tokens"), int):
        return {
            "trigger": ("fraction", 0.85),
            "keep": ("fraction", 0.10),
            "truncate_args_settings": {"trigger": ("fraction", 0.85), "keep": ("fraction", 0.10)},
            "reuse_agent_prompt": False,
        }
    return {
        "trigger": ("tokens", 170_000),
        "keep": ("messages", 6),
        "truncate_args_settings": {"trigger": ("messages", 20), "keep": ("messages", 20)},
        "reuse_agent_prompt": False,
    }


def create_summarization_middleware(
    model: BaseChatModel, backend: BackendProtocol
) -> SummarizationMiddleware:
    """Deep Agents' summarizer with Moldy's settings."""
    return SummarizationMiddleware(
        model=model,
        backend=backend,
        trim_tokens_to_summarize=None,
        **compute_summarization_defaults(model),
    )
