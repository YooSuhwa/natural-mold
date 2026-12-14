"""Serve one fixed document engine on a private Unix socket in a networkless service."""

import os
import re
import select
import signal
import socket
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

MAX_INPUT = 32 * 1024**2
MAX_OUTPUT = 20 * 1024**2
SOCKET = Path("/run/engine/engine.sock")


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def receive(client, size, deadline):
    data = bytearray()
    while len(data) < size:
        client.settimeout(remaining(deadline))
        chunk = client.recv(min(65536, size - len(data)))
        if not chunk:
            raise ConnectionError
        data.extend(chunk)
    return data


def execute(command, client, data, deadline, directory):
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd=directory,
        env={**os.environ, "HOME": directory, "TMPDIR": directory},
    ) as child:
        try:
            if child.stdin is None or child.stdout is None:
                raise OSError("Engine pipes unavailable")
            payload = memoryview(data)
            output = bytearray()
            while True:
                ready, writable, _ = select.select(
                    [client, child.stdout],
                    [child.stdin] if payload else [],
                    [],
                    remaining(deadline),
                )
                if client in ready:
                    raise ConnectionError
                if writable:
                    count = os.write(child.stdin.fileno(), payload[:4096])
                    payload = payload[count:]
                    if not payload:
                        child.stdin.close()
                if child.stdout in ready:
                    block = os.read(child.stdout.fileno(), 65536)
                    if not block:
                        break
                    if len(output) + len(block) > MAX_OUTPUT:
                        return b"\x03"
                    output.extend(block)
            status = child.wait(timeout=remaining(deadline))
            if status == 20:
                return b"\x14"
            if status != 0 or not output:
                return b"\x01"
            return b"\x00" + len(output).to_bytes(4, "big") + output
        finally:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)


def handle(client, pin, printing):
    deadline = time.monotonic() + 75
    client.settimeout(5)
    client.sendall(pin)
    size = int.from_bytes(receive(client, 4, deadline), "big")
    if not 0 < size <= MAX_INPUT:
        return
    data = receive(client, size, deadline)
    if printing:
        try:
            result = execute(
                [sys.executable, "-I", "/vm/worker.py"], client, data, deadline, "/tmp"
            )
        finally:
            folder = Path("/tmp/print")
            for name in ("request", "result"):
                (folder / name).unlink(missing_ok=True)
            with suppress(FileNotFoundError):
                folder.rmdir()
    else:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            result = execute([sys.executable, "/engine/worker.py"], client, data, deadline, tmp)
    client.settimeout(remaining(deadline))
    client.sendall(result)


def main():
    pin = os.environ["ENGINE_ID"]
    kind = os.environ["ENGINE_KIND"]
    active = {
        path.parent.name
        for path in Path("/sys/class/net").glob("*/flags")
        if int(path.read_text(), 16) & 1
    }
    if (
        os.getuid() != 1001
        or active != {"lo"}
        or len(Path("/proc/net/route").read_text().splitlines()) > 1
    ):
        raise SystemExit("Expected an isolated engine")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", pin) or kind not in {"office", "hangul", "print"}:
        raise SystemExit("Invalid document engine")
    with socket.socket(socket.AF_UNIX) as server:
        SOCKET.unlink(missing_ok=True)
        server.bind(str(SOCKET))
        SOCKET.chmod(0o660)
        server.listen(8)
        while True:
            client, _ = server.accept()
            with client, suppress(OSError, subprocess.TimeoutExpired):
                handle(client, pin.encode(), kind == "print")


if __name__ == "__main__":
    main()
