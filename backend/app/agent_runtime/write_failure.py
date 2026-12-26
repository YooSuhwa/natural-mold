"""Carry an uncertain write outcome through LangGraph without publishing error details."""

from collections.abc import Mapping
from typing import Any, Final, Literal

type WriteFailure = Literal["timeout", "disconnected", "unconfirmed"]
WRITE_NOTICE: Final = "요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요."


class WriteFailureText(str):
    """LangGraph's in-process tool-error callback forwards only str(error)."""

    outcome: WriteFailure

    @classmethod
    def from_error(cls, text: str, kind: WriteFailure | None) -> str:
        if kind is None:
            return str(text)
        message = cls(text)
        message.outcome = kind
        return message


def normalized_tool_error(data: object) -> object:
    """Discard caller-supplied classifications before recording a runtime outcome."""
    payload = data[0] if isinstance(data, list) and len(data) == 2 else data
    if not isinstance(payload, dict):
        return data
    payload.pop("moldy_write_failure", None)
    message = payload.get("message")
    if payload.get("event") == "tool-error" and isinstance(message, WriteFailureText):
        payload["moldy_write_failure"] = message.outcome
        payload["message"] = WRITE_NOTICE
    return data


def write_failure(value: object) -> WriteFailure | None:
    if not isinstance(value, str):
        return None
    if value == "timeout":
        return "timeout"
    if value == "disconnected":
        return "disconnected"
    if value == "unconfirmed":
        return "unconfirmed"
    return None


def native_write_failure(data: Mapping[str, object]) -> WriteFailure | None:
    if data.get("event") == "tool-error" and data.get("message") in (WRITE_NOTICE, ""):
        return write_failure(data.get("moldy_write_failure"))
    return None


def write_metadata(outcome: WriteFailure) -> dict[str, Any]:
    return {"moldy": {"isError": True, "writeFailure": outcome}}


def saved_write_failure(frame: Mapping[str, object]) -> WriteFailure | None:
    if frame.get("content") != WRITE_NOTICE:
        return None
    metadata = frame.get("metadata")
    moldy = metadata.get("moldy") if isinstance(metadata, Mapping) else None
    if isinstance(moldy, Mapping) and moldy.get("isError") is True:
        return write_failure(moldy.get("writeFailure"))
    return None
