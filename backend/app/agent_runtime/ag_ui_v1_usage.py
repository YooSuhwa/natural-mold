"""Attribute AG-UI terminal usage to model calls observed in this physical run."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ag_ui.core import TokenUsage
from ag_ui.core.token_usage import aggregate_token_usage, token_usage_from_langchain_metadata
from pydantic import ValidationError

from app.agent_runtime.protocol_usage_normalization import text_value, usage_mapping

_MAX_COUNT = (1 << 53) - 1
_COMPACT_REF_FIELDS = {"id", "type", "index", "checkpoint_id", "checkpoint_ns"}
_MODEL_LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/@-]{0,199}")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def model_usage_label(value: Any) -> str | None:
    if isinstance(value, str) and _MODEL_LABEL.fullmatch(value) and "://" not in value:
        return value
    return None


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= _MAX_COUNT else None


@dataclass
class _Call:
    source_id: str | None = None
    provider: str | None = None
    model: str | None = None
    counts: dict[str, int] = field(default_factory=dict)

    def record(self, name: str, value: int | None) -> None:
        if value is not None:
            self.counts[name] = max(self.counts.get(name, 0), value)

    def sample(self, usage: TokenUsage) -> None:
        self.record("input_tokens", usage.input_tokens)
        self.record("output_tokens", usage.output_tokens)
        self.record("reasoning_tokens", usage.reasoning_tokens)
        self.record("cached_input_tokens", usage.cached_input_tokens)
        self.record("cache_write_input_tokens", usage.cache_write_input_tokens)

    def entry(self) -> TokenUsage | None:
        counts = self.counts
        input_tokens = counts.get("input_tokens")
        output_tokens = counts.get("output_tokens")
        if input_tokens is None or output_tokens is None:
            return None
        if (
            counts.get("cached_input_tokens", 0) + counts.get("cache_write_input_tokens", 0)
            > input_tokens
        ):
            return None
        if counts.get("reasoning_tokens", 0) > output_tokens:
            return None
        return TokenUsage(
            provider=self.provider,
            model=self.model,
            total_tokens=input_tokens + output_tokens,
            **counts,
        )


def message_usage_sample(
    data: Mapping[str, Any], metadata: Mapping[str, Any]
) -> tuple[TokenUsage, Mapping[str, Any]] | None:
    """Select the measured counts and the provider snapshot those counts came from."""
    # A provider can leave zero placeholders in the chunk and report actual
    # totals in its sibling stream metadata. A usable direct snapshot wins.
    zero_sample = None
    for message in (data, metadata):
        usage = usage_mapping(message)
        if not usage:
            continue
        prompt_details = _mapping(usage.get("prompt_tokens_details"))
        completion_details = _mapping(usage.get("completion_tokens_details"))
        sample = token_usage_from_langchain_metadata(
            {
                "input_tokens": usage.get(
                    "input_tokens",
                    usage.get(
                        "prompt_tokens", usage.get("tokens_in", usage.get("total_input_tokens"))
                    ),
                ),
                "output_tokens": usage.get(
                    "output_tokens",
                    usage.get(
                        "completion_tokens",
                        usage.get("tokens_out", usage.get("total_output_tokens")),
                    ),
                ),
                "input_token_details": usage.get("input_token_details")
                or {
                    "cache_read": prompt_details.get(
                        "cached_tokens", usage.get("cache_read_tokens")
                    ),
                    "cache_creation": usage.get("cache_creation_tokens"),
                },
                "output_token_details": usage.get("output_token_details")
                or {
                    "reasoning": completion_details.get("reasoning_tokens"),
                },
            }
        )
        if sample is None or sample.input_tokens is None or sample.output_tokens is None:
            continue
        if sample.input_tokens or sample.output_tokens:
            return sample, usage
        zero_sample = (sample, usage)
    return zero_sample


@dataclass(frozen=True, slots=True)
class _Receipt:
    public_id: str
    source_id: str | None
    # Only a compact values row can prove a call without retaining its counts.
    sample: TokenUsage | None


class RunUsage:
    """One collector per physical run. Only current model messages establish ownership."""

    def __init__(self) -> None:
        self._calls: dict[tuple[str | None, str], _Call] = {}
        self._source_ids: dict[tuple[str | None, str], str] = {}
        # The journal derives a second usage record with an exact parent event ID.
        # In v3 a message-finish has usage but no assistant_msg_id.
        self._derived: dict[tuple[str | None, str], _Receipt] = {}
        self._uncertain = False

    def observe_message(
        self,
        data: Mapping[str, Any],
        *,
        subagent_run_id: str | None,
        public_message_id: str,
        event_id: str | None = None,
    ) -> None:
        """Register a produced assistant message. Never call this for checkpoint values."""
        key = (subagent_run_id, public_message_id)
        call = self._calls.setdefault(key, _Call())
        source = text_value(data.get("id") or data.get("message_id"))
        if source:
            known_public = self._source_ids.setdefault((subagent_run_id, source), public_message_id)
            if known_public != public_message_id or call.source_id not in (None, source):
                self._uncertain = True
            call.source_id = source
        metadata = _mapping(data.get("metadata"))
        response = _mapping(data.get("response_metadata"))
        call.provider = (
            model_usage_label(response.get("model_provider") or metadata.get("model_provider"))
            or model_usage_label(metadata.get("provider"))
            or call.provider
            or model_usage_label(metadata.get("ls_provider"))
        )
        call.model = (
            model_usage_label(
                response.get("model_name") or response.get("model") or metadata.get("model_name")
            )
            or model_usage_label(metadata.get("model"))
            or call.model
            or model_usage_label(metadata.get("ls_model_name"))
        )
        measured = message_usage_sample(data, metadata)
        if measured is not None:
            sample, _ = measured
            call.sample(sample)
            if event_id:
                # collect_protocol_usage_event uses id/assistant_msg_id for the
                # companion. Native v3 message-finish has neither.
                receipt_id = text_value(data.get("id") or data.get("assistant_msg_id"))
                self._derived[subagent_run_id, f"{event_id}:usage"] = _Receipt(
                    public_message_id, receipt_id, sample
                )

    def observe_values_parent(
        self, data: Mapping[str, Any], *, event_id: str, subagent_run_id: str | None
    ) -> None:
        """Remember the exact authorized values row behind a possible journal receipt."""
        messages = data.get("messages")
        if not isinstance(messages, list):
            return
        key = (subagent_run_id, f"{event_id}:usage")
        compact = True
        current_ref: _Receipt | None = None
        multiple_refs = False
        for message in reversed(messages):
            if not isinstance(message, Mapping):
                return
            compact = compact and message.keys() <= _COMPACT_REF_FIELDS
            source = text_value(message.get("id") or message.get("assistant_msg_id"))
            public = self._source_ids.get((subagent_run_id, source)) if source else None
            assistant = str(message.get("type") or message.get("role") or "").lower() in {
                "ai",
                "assistant",
                "aimessage",
                "aimessagechunk",
            }
            metadata = _mapping(message.get("metadata"))
            if usage_mapping(message) or usage_mapping(metadata):
                measured = message_usage_sample(message, metadata)
                # The writer skips all-zero placeholders and selects the last
                # nonzero metered message. Unrecognized samples prove nothing.
                if measured is None:
                    return
                sample, _ = measured
                if not (sample.input_tokens or sample.output_tokens):
                    continue
                if assistant and public:
                    self._derived[key] = _Receipt(public, source, sample)
                return
            if assistant and public:
                multiple_refs = current_ref is not None
                current_ref = _Receipt(public, source, None)
        # Durable checkpoints replaced message bodies with ID/type refs. An
        # unknown/historical ID or multiple current candidate calls cannot
        # establish which model's usage was removed during compaction.
        if compact and current_ref is not None and not multiple_refs:
            self._derived[key] = current_ref

    def _verified_receipt(
        self,
        receipt: _Receipt,
        payload: Mapping[str, Any],
        owner: str | None,
        public: str | None,
    ) -> str | None:
        if (
            public not in (None, receipt.public_id)
            or payload.get("assistant_msg_id") != receipt.source_id
        ):
            return None
        prompt = _count(payload.get("prompt_tokens"))
        completion = _count(payload.get("completion_tokens"))
        if prompt is None or completion is None:
            return None
        call = self._calls[(owner, receipt.public_id)]
        sample = receipt.sample
        if sample is not None:
            if (prompt, completion) != (sample.input_tokens, sample.output_tokens):
                return None
            for key, measured in (
                ("cache_read_tokens", sample.cached_input_tokens),
                ("cache_creation_tokens", sample.cache_write_input_tokens),
            ):
                if key in payload and _count(payload[key]) != (measured or 0):
                    return None
            call.sample(sample)
        else:
            # A compact source has no independent measured pair. Preserve any
            # direct measurement already received for this same model call.
            if (
                call.counts.get("input_tokens", prompt) != prompt
                or call.counts.get("output_tokens", completion) != completion
            ):
                return None
            read = _count(payload.get("cache_read_tokens", 0))
            write = _count(payload.get("cache_creation_tokens", 0))
            if read is None or write is None or read + write > prompt:
                return None
            if (
                call.counts.get("cached_input_tokens", read) != read
                or call.counts.get("cache_write_input_tokens", write) != write
            ):
                return None
            call.record("input_tokens", prompt)
            call.record("output_tokens", completion)
            call.record("cached_input_tokens", read or None)
            call.record("cache_write_input_tokens", write or None)
        return receipt.public_id

    def observe_usage(
        self,
        payload: Mapping[str, Any],
        *,
        subagent_run_id: str | None,
        public_message_id: str | None,
        event_id: str | None = None,
    ) -> str | None:
        """Record attributable usage and return its verified public assistant message ID."""
        source = text_value(payload.get("assistant_msg_id"))
        input_tokens = _count(payload.get("prompt_tokens"))
        output_tokens = _count(payload.get("completion_tokens"))
        if event_id is not None:
            receipt = self._derived.get((subagent_run_id, event_id))
            if receipt is None:
                return None
            return self._verified_receipt(receipt, payload, subagent_run_id, public_message_id)
        if source is None:
            self._uncertain = True
            return None
        known_public = self._source_ids.get((subagent_run_id, source))
        if public_message_id is None and known_public is None:
            # A values event can replay a previous turn's usage under today's run ID.
            return None
        if public_message_id != known_public or known_public is None:
            self._uncertain = True
            return None
        call = self._calls[(subagent_run_id, known_public)]
        if input_tokens is None or output_tokens is None:
            self._uncertain = True
            return None
        call.record("input_tokens", input_tokens)
        call.record("output_tokens", output_tokens)
        # The journal normalizer fills unreported cache counts with zero. Only
        # a nonzero canonical count or an explicit provider detail is evidence.
        call.record("cached_input_tokens", _count(payload.get("cache_read_tokens")) or None)
        call.record(
            "cache_write_input_tokens", _count(payload.get("cache_creation_tokens")) or None
        )
        return known_public

    def terminal_usage(self) -> list[TokenUsage] | None:
        if self._uncertain or not self._calls:
            return None
        entries: list[TokenUsage] = []
        try:
            for call in self._calls.values():
                entry = call.entry()
                if entry is None:
                    return None
                entries.append(entry)
            return aggregate_token_usage(entries)
        except ValidationError:
            # Valid per-call counts may still exceed JS safe integers when summed.
            return None
