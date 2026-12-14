"""One job per disposable offline container. No host paths, mounts or credentials."""

import ast
import base64
import json
import os
from pathlib import Path
import subprocess
import sys

ROOTS = {
    "pptx": Path("/slide-master/.claude/skills/ppt-master"),
    "xlsx": Path("/sources/xlsx"),
    "hwpx": Path("/sources/hwpx"),
}


def preflight(data):
    try:
        tree = ast.parse(data)
    except SyntaxError as exc:
        return f"line {exc.lineno}: {exc.msg}"
    books = set()
    for item in ast.walk(tree):
        if (
            isinstance(item, ast.Assign)
            and isinstance(item.value, ast.Call)
            and isinstance(item.value.func, ast.Name)
            and item.value.func.id == "Book"
        ):
            books.update(t.id for t in item.targets if isinstance(t, ast.Name))
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or any(isinstance(a, ast.Starred) for a in call.args):
            continue
        attr = call.func
        if (
            isinstance(attr, ast.Attribute)
            and attr.attr == "table"
            and isinstance(attr.value, ast.Name)
            and attr.value.id in books
            and len(call.args) < 3
        ):
            keys = {a.arg for a in call.keywords}
            if None not in keys and not set(("cols", "header", "rows")[len(call.args) :]).issubset(
                keys
            ):
                return f"line {call.lineno}: Book.table(cols, header, rows), use table(None, header, rows) for automatic widths."
    return None


def main():
    job = json.load(sys.stdin)
    kind = job["source"]
    root = ROOTS[kind]
    data = base64.b64decode(job["data"], validate=True)
    if job["action"] == "layout" and kind == "hwpx":
        subprocess.run(["node", "/engine/layout.mjs"], input=data, check=True, timeout=55)
        return
    if job["action"] == "reference":
        options = json.loads(data)
        path = (root / options["path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError
        if path.is_dir():
            text = "\n".join(sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir()))
        elif path.suffix.lower() in {".py", ".md", ".txt", ".json", ".yaml"}:
            text = path.read_text()
        else:
            raise ValueError
        start = options["offset"]
        print(
            json.dumps(
                {
                    "length": len(text),
                    "text": text[start : start + (500000 if options.get("bundle") else 12000)],
                },
                ensure_ascii=False,
            )
        )
        return
    if job["action"] != "author":
        raise ValueError
    issue = preflight(data)
    if issue:
        sys.stdout.buffer.write(b"DIAGNOSTIC\n" + issue.encode())
        return
    inputs = Path("inputs")
    inputs.mkdir()
    for name, content in job["assets"].items():
        if not name or name in {".", ".."} or Path(name).name != name:
            raise ValueError
        (inputs / name).write_bytes(base64.b64decode(content, validate=True))
    program = Path("build.py")
    program.write_bytes(data)
    output = Path("result." + kind)
    os.environ.update(
        SKILL_DIR=str(root),
        OUTPUT=str(output.absolute()),
        INPUTS=str(inputs.absolute()),
        PYTHONPATH=os.pathsep.join(
            [
                str(root),
                str(root / "engine"),
                str(root / "scripts"),
                os.environ["PYTHONPATH"],
            ]
        ),
    )
    with open("build.log", "wb") as log:
        result = subprocess.run(
            [sys.executable, str(program), str(output)],
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=55,
        )
    if result.returncode or not output.is_file() or output.is_symlink():
        with open("build.log", "rb") as log:
            log.seek(max(0, os.fstat(log.fileno()).st_size - 1400))
            sys.stdout.buffer.write(b"DIAGNOSTIC\n" + log.read(1400))
        return
    if output.stat().st_size > 20 * 1024**2:
        raise ValueError
    sys.stdout.buffer.write(output.read_bytes())


if __name__ == "__main__":
    main()
