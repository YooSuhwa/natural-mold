"""Measure one private web chat at a time against the disposable Rooms baseline API."""

from __future__ import annotations

import json
import math
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

import httpx
from stack import authenticated_client

_EMAIL = "rooms.benchmark@example.invalid"
_PROMPT = f"Send a short progress update to {_EMAIL}."
_REPLY = "E2E scripted document model is ready."
_TIMINGS = (
    "create_conversation_ms",
    "submit_to_headers_ms",
    "submit_to_first_text_ms",
    "submit_to_terminal_ms",
    "update_title_ms",
)


class UnexpectedReply(ValueError):
    """An HTTP request succeeded but its application-level result was incorrect."""


def _elapsed(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 3)


def _command(conversation_id: str) -> dict[str, Any]:
    # The first-party composer encodes UUIDv4 nibbles as consonants so public
    # command IDs are independent of detectors' phone/name classifications.
    letters = "bcdfghjklmnpqrtv"
    run_id = "moldy-" + "".join(letters[int(digit, 16)] for digit in uuid.uuid4().hex)
    return {
        "threadId": conversation_id,
        "runId": run_id,
        "protocolVersion": "1.0",
        "messages": [{"id": run_id, "role": "user", "content": _PROMPT}],
        "state": {},
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }


async def _turn(client: httpx.AsyncClient, agent_id: str, policy_mode: str) -> dict[str, float]:
    start = time.perf_counter()
    created = await client.post(f"/api/agents/{agent_id}/conversations", json={})
    created.raise_for_status()
    create_ms = _elapsed(start)
    conversation_id = created.json()["id"]
    base = f"/api/conversations/{conversation_id}"
    command = _command(conversation_id)
    first_text_ms = None
    terminal_ms = None
    visible_text = []
    start = time.perf_counter()
    async with client.stream("POST", f"{base}/ag-ui/runs", json=command) as stream:
        headers_ms = _elapsed(start)
        stream.raise_for_status()
        if "text/event-stream" not in stream.headers.get(
            "content-type", ""
        ) or not stream.headers.get("X-Moldy-Message-Id"):
            raise UnexpectedReply("missing input receipt or wrong stream content type")
        async for line in stream.aiter_lines():
            if not line.startswith("data:"):
                continue
            event = json.loads(line.removeprefix("data:"))
            if event["type"] == "RUN_ERROR":
                raise UnexpectedReply("AG-UI run failed")
            if event["type"] == "TEXT_MESSAGE_CONTENT" and event["delta"]:
                if first_text_ms is None:
                    first_text_ms = _elapsed(start)
                visible_text.append(event["delta"])
            if event["type"] == "RUN_FINISHED":
                if terminal_ms is not None or event.get("runId") != command["runId"]:
                    raise UnexpectedReply("duplicate or foreign terminal event")
                terminal_ms = _elapsed(start)
    if first_text_ms is None or terminal_ms is None or "".join(visible_text) != _REPLY:
        raise UnexpectedReply("missing terminal event or incorrect scripted model response")

    # Readback is outside the measured window. Check actual enforcement for
    # each sample, including that the same synthetic email survives when off.
    snapshot = await client.get(
        f"{base}/ag-ui/snapshot", params={"runId": command["runId"], "display": "true"}
    )
    snapshot.raise_for_status()
    user_text = [m["content"] for m in snapshot.json()["messages"] if m["role"] == "user"]
    expected = _PROMPT if policy_mode == "off" else _PROMPT.replace(_EMAIL, "[이메일]")
    if user_text != [expected]:
        raise UnexpectedReply("submitted text does not match the effective display policy")

    title = "Rooms baseline single turn"
    start = time.perf_counter()
    updated = await client.patch(base, json={"title": title})
    updated.raise_for_status()
    update_ms = _elapsed(start)
    if updated.json()["title"] != title:
        raise UnexpectedReply("title write was not acknowledged")
    return dict(
        zip(_TIMINGS, (create_ms, headers_ms, first_text_ms, terminal_ms, update_ms), strict=True)
    )


def _distribution(samples: list[float]) -> dict[str, float] | None:
    if not samples:
        return None
    ordered = sorted(samples)
    return {
        "p50": ordered[math.ceil(len(ordered) * 0.50) - 1],
        "p95": ordered[math.ceil(len(ordered) * 0.95) - 1],
        "max": ordered[-1],
    }


async def run_solo(state: dict[str, Any], *, samples: int = 20) -> dict[str, Any]:
    """Run sequential complete turns under the caller's existing published policy."""
    target = urlsplit(state["api_url"])
    if target.scheme != "http" or target.hostname != "127.0.0.1" or not target.port:
        raise ValueError("solo samples require the isolated loopback API")
    if not 1 <= samples <= 100:
        raise ValueError("samples must be between 1 and 100")
    rows = []
    async with await authenticated_client(state) as client:
        policy = await client.get(f"/api/tenants/{state['tenant_id']}/guardrails/conversation-gate")
        policy.raise_for_status()
        config = policy.json()
        mode = config["configured"]["web_mode"]
        if mode not in {"off", "enforce"} or any(
            config["effective"][path] != mode for path in ("web_ingress", "web_output")
        ):
            raise ValueError("API must report the requested off or enforce web policy")
        for attempt in range(1, samples + 1):
            try:
                row = {"timings": await _turn(client, state["agent_id"], mode)}
            except httpx.HTTPStatusError as exc:
                row = {"error": f"HTTP {exc.response.status_code} ({exc.request.method})"}
            except (httpx.RequestError, UnexpectedReply) as exc:
                row = {
                    "error": str(exc) if isinstance(exc, UnexpectedReply) else type(exc).__name__
                }
            rows.append({"attempt": attempt, **row})
    successes = [row["timings"] for row in rows if "timings" in row]
    return {
        "policy": mode,
        "policy_version": config["policy_version"],
        "client": "HTTP cookie session, AG-UI text and terminal decoded in memory",
        "workload": "new private conversation, one scripted model turn, update title",
        "verified_successes": len(successes),
        "samples": rows,
        "failures": len(rows) - len(successes),
        "percentile": "nearest-rank, verified successful turns only",
        "summary": {key: _distribution([row[key] for row in successes]) for key in _TIMINGS},
    }
