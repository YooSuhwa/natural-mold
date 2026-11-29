"""The one place Moldy reaches into Deep Agents internals (D1).

Deep Agents keeps these helpers private, so a patch release may rename or change them
without notice. Keeping every such import here keeps an upgrade to one file, and
``tests/test_deepagents_private_boundary.py`` pins each symbol's shape, so a release that
moves one fails a test instead of a run.

Why each group is needed:

* graph assembly (``graph``, ``_excluded_middleware``, ``_models``, ``_tools``,
  ``_prompt_caching``, ``_tool_exclusion``, ``harness_profiles``): a prepared lease
  compiles each child's stack ahead of the run exactly as ``create_deep_agent`` would
  (``prepared_child_stack``);
* approval policy (``_merge_fs_interrupt_on``, ``_build_interrupt_on_from_permissions``):
  the guarded approval step must ask exactly what Deep Agents' own step would
  (``connection_guard_order``);
* file reads (``_get_backend_read_file_type``): the secure backends read files the way
  the stock backend does;
* summaries (``_decode_data_url``, ``_extract_data_url``, ``_rewrite_data_url_blocks``):
  the private chat summarizer and the history archive keep inline media the way the stock
  summarizer does.
"""

from __future__ import annotations

from deepagents._excluded_middleware import (
    _apply_excluded_middleware,
    _validate_excluded_middleware_config,
    _verify_excluded_middleware_coverage,
)
from deepagents._models import resolve_model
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
from deepagents.middleware.summarization import (
    _decode_data_url,
    _extract_data_url,
    _rewrite_data_url_blocks,
)
from deepagents.profiles.harness.harness_profiles import (
    _apply_profile_prompt,
    _harness_profile_for_model,
)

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
    "_validate_excluded_middleware_config",
    "_verify_excluded_middleware_coverage",
    "append_prompt_caching_middleware",
    "resolve_model",
]
