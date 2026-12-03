"""Capabilities of the admitted Room text turn, shared by ordinary and prepared workers."""

from collections.abc import Iterable, Mapping
from typing import Any

from app.agent_runtime.middleware_registry import DEEPAGENT_BUILTIN_TYPES, never_runs
from app.agent_runtime.runtime_config import AgentConfig
from app.conversation_gate.decisions import GateReason, GateRejected

# These middleware do not send data to a secondary provider or run a filesystem operation.
# Deep Agents' own tool schemas are removed from the checked provider request.
_TEXT_MIDDLEWARE = DEEPAGENT_BUILTIN_TYPES | {
    "pii",
    "model_call_limit",
    "model_retry",
    "tool_call_limit",
    "tool_retry",
}


def require_room_text_middleware(configs: Iterable[Mapping[str, Any]] | None) -> None:
    """Reject a configured, active middleware whose own calls have no Room text contract."""
    for config in configs or ():
        kind = str(config.get("type"))
        if kind not in _TEXT_MIDDLEWARE and not never_runs(kind):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def configure_room_text(cfg: AgentConfig) -> None:
    """Remove dormant application resources before model, MCP, child or skill preparation."""
    if not cfg.room_text_only:
        return
    if cfg.room_execution is None or cfg.run_path != "chat" or cfg.runtime_profile != "standard":
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if cfg.attachment_inputs is not None or cfg.output_schema is not None:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    require_room_text_middleware(cfg.middleware_configs)
    from app.agent_runtime.room_clock_approval import room_clock_configs

    cfg.tools_config = (
        room_clock_configs(cfg.access_plan, cfg.conversation_gate, cfg.middleware_configs)
        if cfg.room_controls_enabled
        else []
    )
    cfg.agent_skills = None
    cfg.room_skill_connections = ()
    cfg.subagents_config = None
    cfg.subagent_display_names = None
    cfg.steer_store = None
