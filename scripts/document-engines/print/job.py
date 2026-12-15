"""Print a single local document in the offline guest. File descriptors are block devices."""

import base64
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

LIMIT = 20 * 1024**2


def status(path: Path):
    return dict(line.split(":", 1) for line in (path / "status").read_text().splitlines())


def observe_renderers(seen: dict[str, bool]):
    for item in Path("/proc").glob("[0-9]*"):
        try:
            args = (item / "cmdline").read_bytes().replace(b"\0", b" ").split()
            if not args or args[0] != b"/opt/GenOffice/genoffice" or b"--type=renderer" not in args:
                continue
            stats = status(item)
            seen[item.name] = (
                int(stats["Seccomp"]) == 2
                and int(stats["NoNewPrivs"]) == 1
                and int(stats["CapEff"], 16) == 0
                and len(stats["NSpid"].split()) >= 2
                and set(stats["Uid"].split()) == {"1001"}
            )
        except (FileNotFoundError, ProcessLookupError):
            continue


def render(source: str):
    if os.getuid() != 1001 or set(os.listdir("/sys/class/net")) != {"lo"}:
        raise ValueError("Guest isolation")
    state = status(Path("/proc/self"))
    if int(state["NoNewPrivs"]) != 1 or int(state["CapEff"], 16):
        raise ValueError("Guest privilege")
    cmd = [
        "/opt/GenOffice/genoffice",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--headless-export",
        str(Path("input." + source).absolute()),
        "--to",
        "pdf",
        "--out",
        str(Path("output.pdf").absolute()),
        "--json",
    ]
    seen: dict[str, bool] = {}
    with subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ) as app:
        while app.poll() is None:
            observe_renderers(seen)
            time.sleep(0.08)
        if app.returncode or not seen or not all(seen.values()):
            print("Export stopped", app.returncode, seen, file=sys.stderr)
            raise ValueError("Export or sandbox verification failed")
    print(
        "Verified renderer UID=1001 NoNewPrivs=1 CapEff=0 Seccomp=2 nested PID namespace network=lo",
        file=sys.stderr,
    )


def main():
    size = int.from_bytes(sys.stdin.buffer.read(4), "big")
    if not 0 < size <= 32 * 1024**2:
        raise ValueError("Invalid input size")
    job = json.loads(sys.stdin.buffer.read(size))
    source = job["source"]
    if source not in ("docx", "xlsx", "pptx", "md", "html"):
        raise ValueError("Unsupported format")
    Path("input." + source).write_bytes(base64.b64decode(job["data"], validate=True))
    for path, data in (job.get("assets") or {}).items():
        if not re.fullmatch(r"asset[0-9]{1,2}\.(png|jpg)", path):
            raise ValueError("Invalid asset")
        Path(path).write_bytes(base64.b64decode(data, validate=True))
    with subprocess.Popen(
        ["Xvfb", ":89", "-screen", "0", "1280x960x24", "-nolisten", "tcp"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as display:
        try:
            for _ in range(100):
                if Path("/tmp/.X11-unix/X89").exists():
                    break
                time.sleep(0.05)
            render(source)
        finally:
            display.terminate()
    pdf = Path("output.pdf")
    if pdf.is_symlink() or not pdf.is_file() or not 0 < pdf.stat().st_size <= LIMIT:
        raise ValueError("Invalid output")
    result = pdf.read_bytes()
    sys.stdout.buffer.write(b"PRINT001" + len(result).to_bytes(4, "big") + result)


if __name__ == "__main__":
    main()
