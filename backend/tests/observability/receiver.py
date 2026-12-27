"""A Langfuse OTLP endpoint on a real port that keeps what it was sent."""

from __future__ import annotations

import gzip
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from app.config import settings
from app.observability import otlp


@dataclass
class Sent:
    name: str
    trace_id: str
    span_id: str
    parent_id: str
    started: int
    ended: int
    values: dict[str, Any]
    events: int

    def __getitem__(self, name: str) -> Any:
        return self.values.get("langfuse.observation." + name)

    def json(self, name: str) -> Any:
        return json.loads(self[name])


@dataclass
class Receiver:
    status: int = 200
    posts: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)

    @property
    def spans(self) -> list[Sent]:
        otlp.flush()
        found = []
        for _, _, body in self.posts:
            request = ExportTraceServiceRequest.FromString(body)
            for resource in request.resource_spans:
                for scope in resource.scope_spans:
                    found += [_read(span) for span in scope.spans]
        return sorted(found, key=lambda span: span.started)

    def named(self, name: str) -> list[Sent]:
        return [span for span in self.spans if span.name == name]

    @property
    def bytes(self) -> bytes:
        otlp.flush()
        return b"".join(body for _, _, body in self.posts)


def _value(value: Any) -> Any:
    kind = value.WhichOneof("value")
    if kind == "array_value":
        return [_value(item) for item in value.array_value.values]
    return getattr(value, kind)


def _read(span: Any) -> Sent:
    return Sent(
        span.name,
        span.trace_id.hex(),
        span.span_id.hex(),
        span.parent_span_id.hex(),
        span.start_time_unix_nano,
        span.end_time_unix_nano,
        {item.key: _value(item.value) for item in span.attributes},
        len(span.events),
    )


@contextmanager
def receiving(monkeypatch: pytest.MonkeyPatch, status: int = 200) -> Iterator[Receiver]:
    received = Receiver(status)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            return None

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            if self.headers.get("content-encoding") == "gzip":
                body = gzip.decompress(body)
            headers = {name.lower(): value for name, value in self.headers.items()}
            received.posts.append((self.path, headers, body))
            self.send_response(received.status)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name, value in (
        ("langfuse_enabled", None),
        ("langfuse_public_key", "pk-lf-test"),
        ("langfuse_secret_key", "sk-lf-test"),
        ("langfuse_base_url", f"http://127.0.0.1:{server.server_port}/"),
        ("langfuse_sample_rate", 1.0),
    ):
        monkeypatch.setattr(settings, name, value)
    try:
        yield received
    finally:
        otlp.flush()
        server.shutdown()
        server.server_close()
