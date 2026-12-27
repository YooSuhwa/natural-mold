"""Moldy's summary settings stay put when Deep Agents changes its own (summarization_defaults)."""

from __future__ import annotations

import ast
from typing import Any

import pytest
from deepagents.backends import StateBackend
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.agent_runtime.private_chat_summarization import private_chat_summarizer
from app.agent_runtime.summarization_defaults import create_summarization_middleware
from tests.app_sources import app_sources_with


@pytest.mark.parametrize("create", [create_summarization_middleware, private_chat_summarizer])
@pytest.mark.parametrize(
    ("profile", "trigger", "keep", "arguments"),
    [
        (
            {"max_input_tokens": 200_000},
            ("fraction", 0.85),
            ("fraction", 0.10),
            (("fraction", 0.85), ("fraction", 0.10)),
        ),
        (None, ("tokens", 170_000), ("messages", 6), (("messages", 20), ("messages", 20))),
    ],
    ids=["known-window", "unknown-window"],
)
def test_summaries_start_keep_and_shorten_at_fixed_points(
    create: Any, profile: Any, trigger: Any, keep: Any, arguments: Any
) -> None:
    summarizer = create(FakeListChatModel(responses=["요약"], profile=profile), StateBackend())
    assert (summarizer._lc_helper.trigger, summarizer._lc_helper.keep) == (trigger, keep)
    assert (summarizer._truncate_args_trigger, summarizer._truncate_args_keep) == arguments
    assert summarizer._lc_helper.trim_tokens_to_summarize is None
    assert summarizer._reuse_agent_prompt is False


def test_no_module_takes_deepagents_own_summary_settings() -> None:
    settings = {"compute_summarization_defaults", "create_summarization_middleware"}
    offenders = [
        module
        for module, source in app_sources_with({"summarization"})
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").startswith("deepagents")
        and settings & {alias.name for alias in node.names}
    ]
    assert offenders == [], "Import these from app.agent_runtime.summarization_defaults"
