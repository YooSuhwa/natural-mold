"""시스템 프롬프트 블록 빌더 (BE-S10 분리)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from app.agent_runtime.temporal import build_temporal_context_prompt

_assembly_time: ContextVar[datetime | None] = ContextVar("recovery_assembly_time", default=None)


@contextmanager
def recovery_prompt_time(started_at: datetime | None) -> Iterator[None]:
    """Rebuild child prompts before the next worker owns the run, without granting a fence."""
    token = _assembly_time.set(started_at)
    try:
        yield
    finally:
        _assembly_time.reset(token)


def _system_prompt_with_temporal_context(system_prompt: str) -> str:
    from app.chat_recovery.fence import current_run_fence

    fence = current_run_fence()
    reference = fence.started_at if fence else _assembly_time.get()
    if reference is not None and reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    from app.agent_runtime.basic_tools import basis_now, calendar_prompt

    basis = basis_now()
    block = (
        calendar_prompt(basis.zone, basis.calculator, scheduled=basis.scheduled)
        if basis
        else build_temporal_context_prompt(now=reference).strip()
    )
    prompt = system_prompt.strip()
    return f"{prompt}\n\n{block}" if prompt else block


def _memory_tool_instruction_prompt(*, user_scope: bool = True) -> str:
    if user_scope:
        which = (
            "call `propose_memory`, `save_user_memory`, or `save_agent_memory` instead of "
            "only describing what you would do.\n"
            "- Use `propose_memory` when you are unsure whether the memory should be "
            "user-wide or agent-specific; use `save_user_memory` for user-wide "
            "preferences and `save_agent_memory` for this agent's operating notes.\n"
        )
    else:
        which = (
            "call `save_agent_memory` instead of only describing what you would do. This "
            "run cannot reach the user's personal memory.\n"
        )
    return (
        "## Long-term Memory Tool Rules\n"
        "- If the user explicitly asks you to remember, save, or persist a durable "
        "preference or fact, "
        + which
        + (
            "- The server enforces the user's memory policy. In ask mode, save tools "
            "create an approval proposal rather than directly storing the memory.\n"
            "- Do not claim a memory was saved unless a memory tool result says "
            "`memory_saved`. If the tool reports `memory_proposed`, tell the user it "
            "is waiting for approval.\n"
            "- Never store API keys, passwords, tokens, credentials, or government ID "
            "numbers. Ordinary test labels or preference IDs are not secrets by "
            "themselves.\n"
            "- Do not save how far the current task has got, results you just produced, "
            'tool or search output, or a request meant only for this time ("just this '
            'email").\n'
            "- Write the memory in the language the user used, keeping names and values "
            "exactly as they wrote them; do not translate or transliterate."
        )
    )


def _interactive_tool_instruction_prompt() -> str:
    return (
        "## Interactive Tool Rules\n"
        "- If the user explicitly asks you to ask the user, use ask_user, "
        "let them choose, or pick from options, call the `ask_user` tool. "
        "Do not answer with plain text that only describes asking.\n"
        "- For a single-choice option request, call `ask_user` with "
        '`mode="option_list"`, a concise title, the requested options, '
        "`minSelections=1`, and `maxSelections=1`.\n"
        "- If the user explicitly asks to use an available tool or MCP tool, "
        "call the matching tool instead of simulating the tool result in text.\n"
        "- If a tool requires HITL approval, wait for the approval result before "
        "claiming that the tool ran or that the requested side effect happened."
    )


def _artifact_file_instruction_prompt(thread_id: str) -> str:
    return (
        "## Generated File Rules\n"
        "- For diagram-design PNG with compose_studio_draft, follow the attached design guide "
        "and use kind='diagram', title without suffix, code=standalone HTML with inline SVG. "
        "If the user gives a sequence, preserve the wording and order. Keep a simple illustration "
        "focused on those steps. Do not add operating rules, dates, citations or assumptions to "
        "fill space. Verify any requested supporting text against its actual source and the step "
        "it explains. Resolve discrepancies in the draft before requesting export. "
        "Do not write an intermediate file. Use the one returned execute_in_skill command for "
        "the structural and geometry checks and isolated export.\n"
        "- For new studio documents when compose_studio_draft is available, compose in chat "
        "and request execute_in_skill for review, then separately for publication. "
        "Set complete=false for partial Python drafts. Finish all requested content and save "
        "to os.environ['OUTPUT'] in the last part with complete=true. Never guess a command. "
        "Do not write intermediate code or JSON files for these drafts.\n"
        f"- For other files, when the user asks you to create, save, or output a file, "
        "call `write_file` "
        f"with an absolute path under `/conversations/{thread_id}/`.\n"
        f"- Example: `/conversations/{thread_id}/report.md` or "
        f"`/conversations/{thread_id}/charts/summary.csv`.\n"
        "- Do not use `/tmp`, `/runtime`, `/skills`, or `/agents` for user-visible "
        "generated files; those paths are not shown as chat artifacts and may be rejected.\n"
        "- Put intermediate JSON, temporary images and drafts inside "
        f"`/conversations/{thread_id}/.moldy-work/`. This directory is excluded from "
        "artifact cards and downloads. Write final deliverables outside it, including "
        "JSON requested by the user. Only announce final files.\n"
        "- After a file tool succeeds, briefly tell the user the file is ready. Use the checks "
        "actually returned by the tool. Do not claim visual inspection without seeing the image "
        "or routinely ask the user to perform your checks. Flag unresolved material issues. "
        "Do not claim the file was saved if the tool result reports an error."
    )
