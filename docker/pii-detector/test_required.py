"""Run with `python -m unittest test_required` in the detector image."""

# ruff: noqa: S101

import io
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import server  # pyright: ignore[reportMissingImports]  # sibling module in the detector image


class RequiredInspectionTest(unittest.TestCase):
    def setUp(self) -> None:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_port
        ready = threading.Event()
        ready.set()
        self.enterContext(patch.object(server, "_ready", ready))
        self.enterContext(patch.object(server, "API_KEY", ""))
        self.logs = self.enterContext(redirect_stderr(io.StringIO()))

    def post(self, model: str | None, text: str = "synthetic-input") -> tuple[int, dict]:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=3)
        headers = {"X-Moldy-Required-Detector": model} if model is not None else {}
        try:
            conn.request("POST", "/detect", json.dumps({"texts": [text]}), headers)
            with conn.getresponse() as response:
                return response.status, json.load(response)
        finally:
            conn.close()

    def test_canonical_and_legacy_taxonomy(self) -> None:
        hit = {"label": "land_parcel", "start": 0, "end": 3, "score": 1.0}
        with patch.object(server.schift, "detect", return_value=[hit]):
            for model, entity in [(None, "LAND_PARCEL"), (server.MODEL_NAME, "PNU")]:
                status, payload = self.post(model)
                assert status == 200
                assert payload["results"][0][0]["entity"] == entity

    def test_unknown_entity_and_inference_error_are_body_free(self) -> None:
        with patch.object(server.schift, "detect", return_value=[{"label": "synthetic-input"}]):
            assert self.post(server.MODEL_NAME) == (503, {"error": "inference_failed"})
        with patch.object(server.schift, "detect", side_effect=ValueError("synthetic-input")):
            assert self.post(server.MODEL_NAME) == (503, {"error": "inference_failed"})
        assert "synthetic-input" not in self.logs.getvalue()

    def test_wrong_revision_and_busy_service_do_not_run_inference(self) -> None:
        with patch.object(server.schift, "detect") as detect:
            assert self.post("old") == (503, {"error": "model_mismatch"})
            with patch.object(server, "_slots", threading.Semaphore(0)):
                assert self.post(server.MODEL_NAME) == (503, {"error": "busy"})
            detect.assert_not_called()
            assert "queue_timeout" in self.logs.getvalue()
            assert "synthetic-input" not in self.logs.getvalue()

    def test_short_contention_waits_and_excess_waiters_fail_closed(self) -> None:
        registered = threading.Semaphore(0)
        waiters = server._required_waiters  # noqa: SLF001 - observe the configured queue's capacity
        acquire_waiter = waiters.acquire

        def observe_registration(*, blocking: bool) -> bool:
            acquired = acquire_waiter(blocking=blocking)
            if acquired:
                registered.release()
            return acquired

        slots = threading.BoundedSemaphore(server.WORKERS)
        for _ in range(server.WORKERS):
            assert slots.acquire(blocking=False)
        inputs = [f"synthetic-input-{i}" for i in range(4 * server.WORKERS)]
        with (
            patch.object(server, "_slots", slots),
            patch.object(waiters, "acquire", side_effect=observe_registration),
            # The timeout case above exercises the production deadline. Here synchronize
            # all waiters before releasing slots, independently of CI thread scheduling.
            patch.object(server, "REQUIRED_QUEUE_TIMEOUT_SECONDS", 5.0),
            patch.object(server, "detect", return_value=[]) as inference,
            ThreadPoolExecutor(max_workers=len(inputs)) as callers,
        ):
            queued = []
            for text in inputs:
                queued.append(callers.submit(self.post, server.MODEL_NAME, text))
                assert registered.acquire(timeout=1)
            assert self.post(server.MODEL_NAME, "synthetic-input-overflow") == (
                503,
                {"error": "busy"},
            )
            inference.assert_not_called()
            slots.release(server.WORKERS)
            for request in queued:
                assert request.result(2) == (200, {"model": server.MODEL_NAME, "results": [[]]})
            assert sorted(call.args[0] for call in inference.call_args_list) == sorted(inputs)
            assert "queue_full" in self.logs.getvalue()
            assert "queue_timeout" not in self.logs.getvalue()
            assert "synthetic-input" not in self.logs.getvalue()
