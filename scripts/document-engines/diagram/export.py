"""Execute the attached diagram skill's unmodified exporter in a disposable container."""

import base64
import json
from pathlib import Path
import subprocess
import sys


def main():
    job = json.load(sys.stdin)
    if (job["source"], job["target"]) != ("html", "diagram") or job["action"] not in {
        "export",
        "check_export",
    }:
        raise ValueError
    Path("source.html").write_bytes(base64.b64decode(job["data"], validate=True))
    if job["action"] == "check_export":
        for key, name in (
            ("check", "self_check.py"),
            ("geometry", "verify-geometry.py"),
        ):
            Path(name).write_bytes(base64.b64decode(job["assets"][key], validate=True))
            result = subprocess.run(
                [sys.executable, name, "source.html"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            if result.returncode:
                details = result.stdout[:3600].decode("utf-8", "replace").strip()
                print(json.dumps({"findings": name + "\n" + details}))
                return
    Path("export_png.py").write_bytes(base64.b64decode(job["assets"]["script"], validate=True))
    subprocess.run(
        [
            sys.executable,
            "export_png.py",
            "source.html",
            "result.png",
            job["assets"]["scale"],
        ],
        check=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    output = Path("result.png")
    if output.is_symlink() or not output.is_file() or output.stat().st_size > 20 * 1024**2:
        raise ValueError
    sys.stdout.buffer.write(output.read_bytes())


if __name__ == "__main__":
    main()
