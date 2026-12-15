"""One networkless VM per export. The guest receives bytes, never a host path."""

import json
import os
import subprocess
import sys
from pathlib import Path

LIMIT = 20 * 1024**2


def main():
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
        raise ValueError("Host isolation")
    raw = sys.stdin.buffer.read(32 * 1024**2 + 1)
    if len(raw) > 32 * 1024**2:
        raise ValueError("Input too large")
    job = json.loads(raw)
    if (job["action"], job["target"]) != ("convert", "pdf"):
        raise ValueError("Unsupported operation")
    root = Path("/tmp/print")
    root.mkdir(mode=0o700)
    with (root / "request").open("wb") as stream:
        stream.write(len(raw).to_bytes(4, "big"))
        stream.write(raw)
        stream.truncate((len(raw) + 515) // 512 * 512)
    with (root / "result").open("wb") as stream:
        stream.truncate(LIMIT + 512)
    args = [
        "qemu-system-x86_64",
        "-nodefaults",
        "-machine",
        "q35",
        "-cpu",
        "max",
        "-accel",
        "tcg,thread=multi",
        "-smp",
        "3",
        "-m",
        "2350",
        "-nographic",
        "-no-reboot",
        "-monitor",
        "none",
        "-serial",
        "stdio",
        "-nic",
        "none",
        "-kernel",
        "/vm/kernel",
        "-initrd",
        "/vm/start",
        "-append",
        "console=ttyS0 panic=-1 quiet",
        "-drive",
        "file=/vm/root.ext4,format=raw,if=virtio,readonly=on",
        "-drive",
        "file=result,format=raw,if=virtio",
        "-drive",
        "file=request,format=raw,if=virtio,readonly=on",
    ]
    subprocess.run(
        args, cwd=root, stdin=subprocess.DEVNULL, stdout=sys.stderr, timeout=165, check=True
    )
    with (root / "result").open("rb") as stream:
        if stream.read(8) != b"PRINT001":
            raise SystemExit(20)
        size = int.from_bytes(stream.read(4), "big")
        if not 0 < size <= LIMIT:
            raise ValueError("Invalid length")
        data = stream.read(size)
        if len(data) != size or not data.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF")
        sys.stdout.buffer.write(data)


if __name__ == "__main__":
    main()
