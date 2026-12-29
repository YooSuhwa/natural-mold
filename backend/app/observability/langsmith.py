"""LangSmith export under the same content rule as Langfuse.

LangChain sends every run to LangSmith by itself once tracing is on, past Moldy's own masking.
Each process that runs agents calls ``configure_langsmith`` once at start-up. From then on only
``LANGSMITH_TRACING`` turns it on, a conversation's text never leaves, other runs send theirs only
with ``LANGSMITH_CAPTURE_INPUT_OUTPUT`` in a single-tenant deployment, and secrets are masked.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any

from langsmith import Client, configure, tracing_context

from app.agent_runtime.run_secrets import get_run_secrets
from app.config import settings
from app.marketplace.redaction import replace_secret_values
from app.observability.langfuse_redaction import _HEX_SECRET_RE, _SECRET_VALUE_KEYS, _TOKEN_RE

HIDDEN = "[숨김]"
KEPT_PARAMS = frozenset(
    {
        "_type", "max_completion_tokens", "max_output_tokens", "max_tokens", "model", "model_name",
        "stream", "streaming", "temperature", "top_k", "top_p",
    }
)  # fmt: skip
KEPT_NOTES = frozenset(
    {
        "checkpoint_ns", "lc_agent_name", "lc_subagent_tool_call_id", "lc_tool_call_id",
        "revision_id", "thread_id",
    }
)  # fmt: skip
KEPT_PREFIXES = ("langgraph_", "ls_", "moldy_")
_ERROR_TYPE = re.compile(r"^\W*([A-Za-z_][\w.]*)")

_bodies: Client | None = None


def capture_enabled() -> bool:
    return settings.langsmith_capture_input_output and settings.deployment_mode != "multi_tenant"


def _numbers(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _numbers(item) for key, item in value.items()}
    return value if isinstance(value, int | float) else None


def _masked(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _numbers(item)
            if key == "usage_metadata"
            else HIDDEN
            if any(secret in str(key).lower() for secret in _SECRET_VALUE_KEYS)
            and not isinstance(item, int | float)
            else _masked(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_masked(item) for item in value]
    if isinstance(value, str):
        secrets = get_run_secrets()
        text = replace_secret_values(value, secrets, placeholder=HIDDEN) if secrets else value
        return _HEX_SECRET_RE.sub(HIDDEN, _TOKEN_RE.sub(HIDDEN, text))
    return value


def _names_only(payload: dict[str, Any]) -> dict[str, Any]:
    """The text of an exception may quote the request, so only its type is kept."""
    if isinstance(payload.get("error"), str):
        kind = _ERROR_TYPE.match(payload["error"])
        payload = {**payload, "error": f"{kind.group(1) if kind else 'Error'} {HIDDEN}"}
    return _masked(payload)


def _facts(extra: dict[str, Any]) -> dict[str, Any]:
    """Only what is known to hold no text of a person: the rest of ``extra`` quotes tool and
    subagent descriptions, stop words and whatever a caller put in the run's settings.
    """
    params, notes = extra.get("invocation_params") or {}, extra.get("metadata") or {}
    plain = {
        key: value
        for key, value in notes.items()
        if (key in KEPT_NOTES or key.startswith(KEPT_PREFIXES))
        and isinstance(value, str | int | float)
    }
    if usage := notes.get("usage_metadata"):
        plain["usage_metadata"] = usage
    return {
        "metadata": plain,
        "invocation_params": {
            key: value
            for key, value in params.items()
            if key in KEPT_PARAMS and isinstance(value, str | int | float)
        },
    }


def _checked(send: Callable[..., None]) -> Callable[..., None]:
    @wraps(send)
    def checked(client: _MoldyClient, *given: Any, **run: Any) -> None:
        extra = run.get("extra") or {}
        run["extra"] = _masked(extra) if client.bodies else _facts(extra)
        run["events"] = [
            {name: event[name] for name in ("name", "time") if name in event}
            for event in run.get("events") or []
        ]
        run |= {name: None for name in ("serialized", "attachments") if name in run}
        send(client, *given, **run)

    return checked


class _MoldyClient(Client):
    """``hide_inputs`` and ``hide_outputs`` cover two fields of a run. This covers the others."""

    bodies = False
    create_run = _checked(Client.create_run)
    update_run = _checked(Client.update_run)


def _client(*, bodies: bool) -> Client:
    """``tracing_mode`` is given here because the environment can switch the SDK to OpenTelemetry,
    where a run is written to spans that any exporter of the process may pick up.
    """
    client = _MoldyClient(
        tracing_mode="langsmith",
        api_url=settings.langsmith_endpoint or None,
        api_key=settings.langsmith_api_key or None,
        hide_inputs=not bodies,
        hide_outputs=not bodies,
        anonymizer=_masked if bodies else _names_only,
    )
    client.bodies = bodies
    return client


def configure_langsmith() -> bool:
    """Install the client LangChain uses. False when tracing is off."""
    global _bodies

    _bodies = None
    if not settings.langsmith_tracing:
        configure(enabled=False)
        return False
    if capture_enabled():
        _bodies = _client(bodies=True)
    configure(
        enabled=True,
        client=_client(bodies=False),
        project_name=settings.langsmith_project or None,
    )
    return True


@contextmanager
def langsmith_bodies(*, chat: bool) -> Iterator[None]:
    """Let one run that is not a conversation send its text, when the operator asked for it."""
    if chat or _bodies is None:
        yield
        return
    with tracing_context(client=_bodies, project_name=settings.langsmith_project or None):
        yield
