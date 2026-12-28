"""Hydrate stored runtime summarization policy into Deep Agents middleware."""

from __future__ import annotations

from typing import assert_never

from deepagents.backends import BackendProtocol
from deepagents.middleware.summarization import SummarizationMiddleware
from langchain_core.language_models import BaseChatModel

from app.agent_runtime.archive_summarization import (
    ArchiveSummarizationMiddleware,
    LegacyArchiveSummarizationMiddleware,
    chat_archive_writes_for,
)
from app.agent_runtime.runtime_policy import (
    ResolvedRuntimePolicy,
    SummarizationAutoPolicyV1,
    SummarizationPresetPolicyV1,
)
from app.agent_runtime.summarization_defaults import (
    SentToolsSummarizer,
    compute_summarization_defaults,
)


class RuntimeSummarizationPolicyError(Exception):
    """The trusted policy cannot be hydrated for the effective model."""

    code = "RUNTIME_SUMMARIZATION_POLICY_INVALID"

    def __str__(self) -> str:
        return self.code


def create_stored_summarization_middleware(
    policy: ResolvedRuntimePolicy,
    model: BaseChatModel,
    backend: BackendProtocol,
) -> SummarizationMiddleware:
    """Create the sole summarizer authorized by a validated stored policy."""

    if policy.source != "stored":
        raise RuntimeSummarizationPolicyError

    middleware = SentToolsSummarizer
    archive_chat_history = chat_archive_writes_for(backend)
    if archive_chat_history is not None:
        middleware = (
            ArchiveSummarizationMiddleware
            if archive_chat_history
            else LegacyArchiveSummarizationMiddleware
        )
    match policy.effective.summarization:
        case SummarizationAutoPolicyV1():
            defaults = compute_summarization_defaults(model)
            return middleware(
                model=model,
                backend=backend,
                trim_tokens_to_summarize=None,
                **defaults,
            )
        case SummarizationPresetPolicyV1(preset="balanced_context_v1"):
            profile = getattr(model, "profile", None)
            max_input_tokens = (
                profile.get("max_input_tokens") if isinstance(profile, dict) else None
            )
            if type(max_input_tokens) is not int or max_input_tokens <= 0:
                raise RuntimeSummarizationPolicyError
            return middleware(
                model=model,
                backend=backend,
                trigger=("fraction", 0.80),
                keep=("fraction", 0.15),
                trim_tokens_to_summarize=None,
                truncate_args_settings={
                    "trigger": ("fraction", 0.70),
                    "keep": ("fraction", 0.10),
                    "max_length": 2000,
                    "truncation_text": "...(truncated)",
                },
                reuse_agent_prompt=False,
            )
        case unreachable:
            assert_never(unreachable)
