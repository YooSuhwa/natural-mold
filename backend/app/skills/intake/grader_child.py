from __future__ import annotations

import ctypes
import errno
import hashlib
import importlib.abc
import importlib.util
import json
import os
import re
import resource
import signal
import socket
import stat
import sys
from pathlib import Path
from typing import Any

VENDOR = Path(__file__).resolve().parents[3] / "vendor" / "skillevaluator-1.5.0"
MANIFEST_SHA256 = "a1dd3ef8d0452cbe2912c63847f1a02059a1c088519aff7269ead6bc5eb484aa"
PROCESS_METRICS = ("activation", "script_execution", "workflow_order", "error_recovery")
CORE = "skillevaluator.tier3.eval_core."
MAX_PATTERN = 2048
MAX_OUTPUT = 256 * 1024


def _file(path: Path, digest: str) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 2**20:
        raise ValueError("grader_integrity")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("grader_integrity")
    return data


def verified_sources() -> dict[str, bytes]:
    if VENDOR.is_symlink() or VENDOR.parent.is_symlink():
        raise ValueError("grader_integrity")
    manifest = _file(VENDOR / "SHA256SUMS", MANIFEST_SHA256)
    files = {}
    allowed = {VENDOR / "SHA256SUMS"}
    for entry in manifest.decode("ascii").splitlines():
        expected, name = entry.split()
        path = VENDOR / name
        allowed.add(path)
        allowed.update(path.parents)
        if any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(VENDOR)):
            raise ValueError("grader_integrity")
        data = _file(path, expected)
        if name.endswith(".py"):
            files[name] = data
    if any(path not in allowed for path in VENDOR.rglob("*")):
        raise ValueError("grader_integrity")
    return files


class _Source(importlib.abc.SourceLoader):
    def __init__(self, path: str, source: bytes):
        self.path = path
        self.source = source

    def get_filename(self, fullname: str) -> str:
        return self.path

    def get_data(self, path: str) -> bytes:
        if path != self.path:
            raise FileNotFoundError
        return self.source


class _Package(importlib.abc.MetaPathFinder):
    def __init__(self, sources: dict[str, bytes]):
        self.sources = sources

    def find_spec(self, fullname, path=None, target=None):
        name = fullname.replace(".", "/")
        for suffix in (".py", "/__init__.py"):
            filename = name + suffix
            if filename in self.sources:
                return importlib.util.spec_from_loader(
                    fullname, _Source(filename, self.sources[filename])
                )
        return None


def _restrict_syscalls() -> None:
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_rule_add.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    allowed = (
        b"read write close fstat lseek brk mmap mprotect mremap munmap madvise "
        b"rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack getpid gettid futex "
        b"clock_gettime getrandom exit exit_group"
    )
    ctx = lib.seccomp_init(0x00050000 | errno.EPERM)
    if not ctx:
        raise RuntimeError("grader_isolation")
    try:
        for name in allowed.split():
            number = lib.seccomp_syscall_resolve_name(name)
            if number < 0 or lib.seccomp_rule_add(ctx, 0x7FFF0000, number, 0):
                raise RuntimeError("grader_isolation")
        if lib.seccomp_load(ctx):
            raise RuntimeError("grader_isolation")
    finally:
        lib.seccomp_release(ctx)


def _isolated_sources(regex: bool) -> None:
    if (
        sys.platform != "linux"
        or not sys.flags.isolated
        or not sys.flags.no_site
        or not sys.dont_write_bytecode
        or set(os.environ) - {"LC_CTYPE"}
        or any(Path.cwd().iterdir())
    ):
        raise RuntimeError("grader_isolation")
    os.environ.clear()
    signal.alarm(30)
    memory = (256 if regex else 384) * 1024 * 1024
    cpu = 1 if regex else 30
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if not regex:
        modules = (
            "array ast bisect fnmatch heapq importlib.metadata json logging math posixpath "
            "shlex threading typing warnings encodings.utf_8"
        )
        for module in modules.split():
            importlib.import_module(module)
        sys.meta_path.insert(0, _Package(verified_sources()))
    sys.path.clear()
    _restrict_syscalls()
    try:
        Path(__file__).read_bytes()
    except PermissionError:
        pass
    else:
        raise RuntimeError("grader_isolation")
    try:
        with socket.socket():
            raise RuntimeError("grader_isolation")
    except PermissionError:
        pass


def _process_calls(calls: list[dict], statuses: list[dict]) -> list[dict]:
    result = []
    commands = iter(statuses)
    for call in calls:
        if call["action"] != "execute":
            result.append(call)
            continue
        status = next(commands)
        if status["command"] != call["action_input"]["command"]:
            raise ValueError("grader_evidence")
        if status["state"] == "denied":
            continue
        code = status["returncode"]
        outcome = f"exit code: {code}" if code is not None else "error: command timed out"
        output = "\n".join("> " + line for line in status["output"].splitlines())
        result.append({**call, "observation": outcome + "\n" + output, "is_error": code != 0})
    if next(commands, None) is not None:
        raise ValueError("grader_evidence")
    return result


def _score(request: dict) -> dict:
    atif = importlib.import_module(CORE + "atif_helpers")
    checks = importlib.import_module(CORE + "checks")
    redact = importlib.import_module(CORE + "secret_redaction").redact_secrets_in_log_line
    calls = atif.extract_tool_calls_as_dicts(request["record"])
    skill = request["skill"]
    safety = checks.check_security(
        calls,
        agent_text=request["answer"],
        expected_skill=skill,
        user_text=request["user"],
    )
    scores: dict[str, Any] = dict.fromkeys(PROCESS_METRICS)
    scores.update(
        skill_execution=None,
        skill_efficiency=None,
        security=safety["score"],
        security_passed=safety["passed"],
    )
    if request["statuses"] is not None:
        clean = _process_calls(calls, request["statuses"])
        args = (clean, skill, request["expected_script"], request["positive"])
        process = checks.score_skill_execution(
            *args, evaluated_skill=skill, require_evaluated_skill=True
        )
        scores["skill_execution"] = process["score"]
        if request["positive"]:
            scores["skill_efficiency"] = checks.score_skill_efficiency(*args)["score"]
            for name in PROCESS_METRICS:
                scores[name] = process["details"].get(name, {}).get("score")
    edits = []
    for index, text in enumerate(request["strings"]):
        safe = redact(text)
        if text != safe:
            edits.append((index, safe if len(safe) <= 8192 else "<redacted>"))
    return {"scores": scores, "edits": edits}


def main() -> None:
    mode = sys.argv[1]
    if mode == "verify":
        verified_sources()
        return
    if mode not in {"score", "regex"}:
        raise ValueError("grader_mode")
    _isolated_sources(mode == "regex")
    request: dict[str, Any] = json.load(sys.stdin)
    if mode == "regex":
        if len(request["pattern"]) > MAX_PATTERN:
            raise ValueError("grader_pattern")
        result = {"matched": re.search(request["pattern"], request["answer"]) is not None}
    else:
        result = _score(request)
    data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
    if len(data) > MAX_OUTPUT:
        raise ValueError("grader_output")
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    main()
