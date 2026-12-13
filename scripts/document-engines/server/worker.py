"""Single-use GenOffice worker. Mount no host paths or credentials."""

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    if not os.getuid() or Path("/sys/class/net/eth0").exists():
        raise RuntimeError("Isolation required")
    request = json.loads(sys.stdin.buffer.read(32 * 1024**2))
    source, target = request["source"], request["target"]
    verb = request["action"]
    if (verb, source, target) not in {
        ("create", "md", "docx"),
        ("create", "json", "xlsx"),
        ("create", "json", "pptx"),
        ("convert", "md", "docx"),
        *(("convert", ext, "pdf") for ext in ("docx", "pptx", "xlsx", "md", "html")),
        ("render", "pptx", "png"),
        ("check", "docx", "docx"),
        ("check", "pptx", "pptx"),
        ("edit", "xlsx", "xlsx"),
    }:
        raise ValueError("Invalid operation")
    with tempfile.TemporaryDirectory() as folder:
        os.chdir(folder)
        src, dst = Path(f"input.{source}"), Path(f"result.{target}")
        src.write_bytes(base64.b64decode(request["data"], validate=True))
        for name, encoded in (request.get("assets") or {}).items():
            if not re.fullmatch(r"asset[0-9]{1,2}\.(png|jpg|gif|webp)", name):
                raise ValueError("Unsupported image path")
            Path(name).write_bytes(base64.b64decode(encoded, validate=True))
        if verb == "check":
            dst = src
            args = (
                ["docs", "check", str(src)]
                if source == "docx"
                else ["slides", "audit", str(src)]
            )
        elif verb == "edit":
            ops = [
                {
                    "op": "set_cell",
                    "address": i["address"],
                    "expectedValue": int(i["before"]),
                    "value": int(i["after"]),
                }
                for i in request["changes"]
            ]
            Path("ops.json").write_text(json.dumps(ops))
            args = ["sheet", "apply", str(src), "--ops", "ops.json", "--out", str(dst)]
        elif verb == "render":
            args = ["render", str(src), "--out", "pages"]
            dst = Path("pages/input-01.png")
        elif verb == "create" or target == "pdf":
            args = [
                "create",
                "--type",
                target,
                "--spec" if target == "pptx" else "--from",
                str(src),
                "--out",
                str(dst),
            ]
            if target == "xlsx":
                args.append("--header")
        else:
            args = ["convert", str(src), "--to", target, "--out", str(dst)]
        result = subprocess.run(
            ["node", "/engine/cli/genoffice.cjs", *args, "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=65,
        )
        if result.returncode:
            if b"app_unavailable" in result.stdout + result.stderr:
                sys.exit(20)
            sys.exit(21)
        if (
            dst.is_symlink()
            or not dst.is_file()
            or not 0 < dst.stat().st_size <= 20 * 1024**2
        ):
            sys.exit(22)
        sys.stdout.buffer.write(dst.read_bytes())


if __name__ == "__main__":
    main()
