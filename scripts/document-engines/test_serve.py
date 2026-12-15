import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import serve


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.server, self.client = socket.socketpair()
        self.addCleanup(self.server.close)
        self.addCleanup(self.client.close)
        self.folder = self.enterContext(tempfile.TemporaryDirectory())

    def execute(self, code, data=b"job", seconds: float = 5):
        return serve.execute(
            [sys.executable, "-c", "import sys,time;" + code],
            self.server,
            data,
            time.monotonic() + seconds,
            self.folder,
        )

    def test_full_duplex_output_larger_than_pipe_buffer(self):
        data = b"abc" * 100000
        result = self.execute("sys.stdout.buffer.write(sys.stdin.buffer.read())", data)
        self.assertEqual(result, b"\x00" + len(data).to_bytes(4, "big") + data)

    def test_disconnected_job_cannot_publish_or_block_next_request(self):
        self.client.close()
        with self.assertRaises(ConnectionError):
            self.execute("time.sleep(10)")

    def test_timeout_releases_child_and_no_partial_output_is_served(self):
        with self.assertRaises(TimeoutError):
            self.execute("print('incomplete',flush=True);time.sleep(10)", seconds=0.2)
        self.assertEqual(self.execute("print('incorrect');sys.exit(1)"), b"\x01")
        self.assertEqual(self.execute("sys.exit(20)"), b"\x14")
        self.assertEqual(self.execute("print('ok')"), b"\x00\x00\x00\x00\x03ok\n")

    def test_limit_and_short_input(self):
        with patch.object(serve, "MAX_OUTPUT", 2):
            self.assertEqual(self.execute("print('too large')"), b"\x03")
        self.client.sendall(b"abc")
        self.client.close()
        with self.assertRaises(ConnectionError):
            serve.receive(self.server, 4, time.monotonic() + 2)
