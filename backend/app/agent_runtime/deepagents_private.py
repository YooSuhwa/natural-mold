"""The one place Moldy reaches into Deep Agents internals (D1).

Deep Agents keeps these helpers private, so a patch release may rename or change them
without notice. Keeping every such import here keeps an upgrade to one file, and
``tests/test_deepagents_private_boundary.py`` pins each symbol's shape, so a release that
moves one fails a test instead of a run.

Why each group is needed:

* graph assembly (``graph``, ``_excluded_middleware``, ``_tools``,
  ``_prompt_caching``, ``_tool_exclusion``, ``harness_profiles``): a prepared lease
  compiles each child's stack ahead of the run exactly as ``create_deep_agent`` would
  (``prepared_child_stack``);
* approval policy (``_merge_fs_interrupt_on``, ``_build_interrupt_on_from_permissions``):
  the guarded approval step must ask exactly what Deep Agents' own step would
  (``connection_guard_order``);
* file reads (``_get_backend_read_file_type``): the secure backends read files the way
  the stock backend does;
* the shared memo (``_strip_html_comments``): the memo file reads as Deep Agents would read
  it, without its HTML comments;
* team member graphs (``compiled_subagents``): the protected checkpointer must know the
  names used by the graphs that the ``task`` tool keeps to itself;
* tool texts (``offered_tools``): Deep Agents takes another one only from a profile that every
  graph of the process shares;
* summaries (``_decode_data_url``, ``_extract_data_url``, ``_rewrite_data_url_blocks``):
  the private chat summarizer and the history archive keep inline media the way the stock
  summarizer does.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

from deepagents._excluded_middleware import (
    _apply_excluded_middleware,
    _validate_excluded_middleware_config,
    _verify_excluded_middleware_coverage,
)
from deepagents._tools import _apply_tool_description_overrides
from deepagents.backends.utils import _get_backend_read_file_type
from deepagents.graph import (
    _REQUIRED_MIDDLEWARE_CLASSES,
    _REQUIRED_MIDDLEWARE_NAMES,
    _apply_custom_middleware,
    _bind_backend,
    _merge_fs_interrupt_on,
    _passed_skills_sources,
)
from deepagents.middleware._fs_interrupt import _build_interrupt_on_from_permissions
from deepagents.middleware._prompt_caching import append_prompt_caching_middleware
from deepagents.middleware._tool_exclusion import _ToolExclusionMiddleware
from deepagents.middleware.memory import _strip_html_comments
from deepagents.middleware.summarization import (
    _decode_data_url,
    _extract_data_url,
    _rewrite_data_url_blocks,
)
from deepagents.profiles.harness.harness_profiles import (
    _apply_profile_prompt,
    _harness_profile_for_model,
)
from langchain_core.runnables import RunnableBinding
from langchain_core.tools import BaseTool
from langgraph.pregel import Pregel


def offered_tools(graph: Any) -> Mapping[str, BaseTool]:
    """``graph``'s own tools by name, the same objects that its model step offers."""
    nodes = getattr(graph, "nodes", None)
    node = nodes.get("tools") if isinstance(nodes, Mapping) else None
    return getattr(getattr(node, "bound", None), "tools_by_name", {})


def compiled_subagents(graph: Any) -> list[Pregel]:
    """The team member graphs that ``graph``'s own ``task`` tool runs."""
    run = getattr(offered_tools(graph).get("task"), "coroutine", None)
    if run is None:
        return []
    runnables = inspect.getclosurevars(run).nonlocals.get("subagent_graphs", {}).values()
    graphs = [item.bound if isinstance(item, RunnableBinding) else item for item in runnables]
    return [item for item in graphs if isinstance(item, Pregel)]


__all__ = [
    "_REQUIRED_MIDDLEWARE_CLASSES",
    "_REQUIRED_MIDDLEWARE_NAMES",
    "_ToolExclusionMiddleware",
    "_apply_custom_middleware",
    "_apply_excluded_middleware",
    "_apply_profile_prompt",
    "_apply_tool_description_overrides",
    "_bind_backend",
    "_build_interrupt_on_from_permissions",
    "_decode_data_url",
    "_extract_data_url",
    "_get_backend_read_file_type",
    "_harness_profile_for_model",
    "_merge_fs_interrupt_on",
    "_passed_skills_sources",
    "_rewrite_data_url_blocks",
    "_strip_html_comments",
    "_validate_excluded_middleware_config",
    "_verify_excluded_middleware_coverage",
    "append_prompt_caching_middleware",
    "compiled_subagents",
    "offered_tools",
]
