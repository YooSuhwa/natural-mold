"""Execute the attached diagram skill's unmodified exporter in a disposable container."""

import base64
import json
from pathlib import Path
import subprocess
import sys


def main():
    job = json.load(sys.stdin)
    if (job["action"], job["source"], job["target"]) != ("export", "html", "diagram"):
        raise ValueError
    Path("source.html").write_bytes(base64.b64decode(job["data"], validate=True))
    Path("export_png.py").write_bytes(base64.b64decode(job["assets"]["script"], validate=True))
    subprocess.run(
        [sys.executable, "export_png.py", "source.html", "result.png", job["assets"]["scale"]],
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
