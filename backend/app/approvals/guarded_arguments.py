"""Pin restored tool arguments without putting their values on a review card."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class _View:
    call_id: str
    shown: Mapping[str, Any]
    sent: Mapping[str, str] = field(repr=False)


_view: ContextVar[_View | None] = ContextVar("guarded_approval_view", default=None)


@contextmanager
def guarded_call(call_id: str, shown: Mapping[str, Any], sent: Mapping[str, Any]) -> Iterator[None]:
    from app.approvals.service import digest

    token = _view.set(_View(call_id, shown, {name: digest(value) for name, value in sent.items()}))
    try:
        yield
    finally:
        _view.reset(token)


def reapproval_args(call_id: str, sent: Mapping[str, Any]) -> dict[str, Any]:
    from app.approvals.service import ApprovalStale, digest

    current = _view.get()
    if current is None or current.call_id != call_id:
        return dict(sent)
    view: dict[str, Any] = {}
    for name, value in sent.items():
        if name not in current.sent:
            view[name] = value
        elif current.sent[name] == digest(value):
            view[name] = current.shown[name]
        else:
            raise ApprovalStale("arguments_changed")
    return view


def argument_proof(call_id: str, shown: Any, sent: Any) -> dict[str, str]:
    from app.approvals.service import digest

    return {"call_id": call_id, "shown": digest(shown), "sent": digest(sent)}


def execution_digest(action: Mapping[str, Any], review: Mapping[str, Any], call_id: str) -> str:
    from app.approvals.service import ApprovalStale, digest

    shown = digest(action.get("args"))
    proof = review.get("guarded_arguments")
    if proof is None:
        return shown
    if (
        not isinstance(proof, Mapping)
        or proof.get("call_id") != call_id
        or proof.get("shown") != shown
        or not isinstance(sent := proof.get("sent"), str)
        or len(sent) != 64
        or any(char not in "0123456789abcdef" for char in sent)
    ):
        raise ApprovalStale("arguments_changed")
    return sent
