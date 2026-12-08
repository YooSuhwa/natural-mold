import argparse
import os
import subprocess
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from scan import language_for, scan_file


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def prose(path: str, source: bytes) -> Iterator[dict]:
    for comment in scan_file(path, source):
        if not comment["protected"]:
            yield comment


def blob(reader: subprocess.Popen[bytes], oid: str) -> bytes:
    if reader.stdin is None or reader.stdout is None:
        raise RuntimeError("Git object reader is unavailable")
    reader.stdin.write(oid.encode("ascii") + b"\n")
    reader.stdin.flush()
    header = reader.stdout.readline().split()
    if len(header) != 3 or header[1] != b"blob":
        raise RuntimeError(f"Git could not read blob {oid}")
    content = reader.stdout.read(int(header[2]))
    if reader.stdout.read(1) != b"\n":
        raise RuntimeError(f"Incomplete Git blob {oid}")
    return content


def changes(base: str, staged: bool) -> Iterator[tuple[str, bytes, str, bytes]]:
    args = ["diff", "--raw", "--no-abbrev", "-z", "--find-renames", "--ignore-submodules=all"]
    if staged:
        args.append("--cached")
    fields = iter(git(*args, base, "--").split(b"\0"))
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as reader:
        for header in fields:
            if not header:
                break
            old_mode, new_mode, old_oid, new_oid, status = header[1:].decode("ascii").split()
            old_path = os.fsdecode(next(fields))
            path = os.fsdecode(next(fields)) if status.startswith("R") else old_path
            if not new_mode.startswith("100") or not language_for(path):
                continue
            original = b""
            if old_mode.startswith("100") and language_for(old_path):
                original = blob(reader, old_oid)
            current = blob(reader, new_oid) if staged else Path(path).read_bytes()
            yield old_path, original, path, current
    if not staged:
        for name in git("ls-files", "-z", "--others", "--exclude-standard").split(b"\0"):
            path = os.fsdecode(name)
            if path and language_for(path) and not Path(path).is_symlink() and Path(path).is_file():
                yield path, b"", path, Path(path).read_bytes()


def lint(base: str, staged: bool) -> int:
    commit = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").decode().strip()
    errors = 0
    for old_path, original, path, current in changes(commit, staged):
        remaining = Counter(c["text"] for c in prose(old_path, original)) if original else Counter()
        for comment in prose(path, current):
            text = comment["text"]
            if remaining[text]:
                remaining[text] -= 1
            else:
                print(f"{path}:{comment['start']}: new prose comment")
                errors += 1
    return int(bool(errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Reject additions to the repository's prose comments."
    )
    parser.add_argument(
        "--base", default="HEAD", help="compare against this commit (default: HEAD)"
    )
    parser.add_argument("--staged", action="store_true", help="check the index only")
    args = parser.parse_args()
    os.chdir(os.fsdecode(git("rev-parse", "--show-toplevel")).rstrip("\n"))
    raise SystemExit(lint(args.base, args.staged))
