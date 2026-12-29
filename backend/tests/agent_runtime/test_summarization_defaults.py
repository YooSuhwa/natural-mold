"""Moldy's summary settings stay put when Deep Agents changes its own (summarization_defaults)."""

from __future__ import annotations

import ast
from itertools import pairwise
from typing import Any

import pytest
from deepagents.backends import StateBackend
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage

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
        (None, ("tokens", 170_000), ("messages", 6), (("tokens", 170_000), ("messages", 20))),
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


def test_a_long_chat_with_an_unknown_window_never_changes_what_it_sent() -> None:
    model = FakeListChatModel(responses=["답변"])
    summarizer = create_summarization_middleware(model, StateBackend())
    history: list[AnyMessage] = [HumanMessage(content="보고서를 이어서 써 주세요", id="ask")]
    sent: list[list[AnyMessage]] = []

    def answer(request: ModelRequest) -> ModelResponse:
        sent.append(request.messages)
        return ModelResponse(result=[AIMessage(content="답변")])

    for number in range(40):
        request = ModelRequest(model=model, messages=[*history], state={"messages": [*history]})
        summarizer.wrap_model_call(request, answer)
        call = {
            "name": "write_file",
            "id": f"write-{number}",
            "args": {"file_path": f"/{number}.md", "content": "본문 " * 1_000},
        }
        history += [
            AIMessage(content="", id=f"call-{number}", tool_calls=[call]),
            ToolMessage(content="저장했습니다", id=f"saved-{number}", tool_call_id=call["id"]),
        ]
    continued = [later[: len(earlier)] == earlier for earlier, later in pairwise(sent)]
    assert (sum(continued), len(continued)) == (39, 39)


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
