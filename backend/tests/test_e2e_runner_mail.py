"""The wait for the test inbox while its container is still starting."""

from __future__ import annotations

import socket
import struct
import sys
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import e2e_runner_mail as mail
from postgres_runner_runtime import OwnedContainer

_READY = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
_RESET = struct.pack("ii", 1, 0)


@pytest.mark.parametrize("reset", [True, False], ids=["reset", "closed"])
def test_an_inbox_that_drops_the_first_connection_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, reset: bool
) -> None:
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(30)

    def answer() -> None:
        for ready in (False, True):
            connection, _ = server.accept()
            with connection:
                connection.recv(4096)
                if ready:
                    connection.sendall(_READY)
                elif reset:
                    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, _RESET)

    monkeypatch.setattr(
        mail, "run_command", lambda *_, **__: SimpleNamespace(returncode=0, stdout="inbox\n")
    )
    monkeypatch.setattr(mail, "inspect_identity", lambda _: ("inbox", "owner"))
    monkeypatch.setattr(mail, "_port", lambda *_: server.getsockname()[1])
    thread = Thread(target=answer, daemon=True)
    thread.start()
    with server:
        found = mail.start_test_inbox(OwnedContainer("owner", "run", "inbox"), "3000")
        thread.join(30)

    assert found["E2E_ACCOUNT_INBOX"].startswith("http://127.0.0.1:")
