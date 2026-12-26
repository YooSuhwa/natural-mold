from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from app.skills.package_hash import PackageHashError, canonical_path, register_path

from .agent_record import AgentRecord, recorded_command

_SCRIPT_ENGINES = {".py": "python", ".js": "node", ".mjs": "node", ".cjs": "node"}
_READ_TOOLS = frozenset({"ls", "read_file", "glob", "grep"})


def _canonical(path: str) -> bool:
    try:
        return isinstance(path, str) and canonical_path(path) == path
    except PackageHashError:
        return False


def _engine(script: str) -> str | None:
    if _canonical(script) and script.startswith("scripts/"):
        return _SCRIPT_ENGINES.get(PurePosixPath(script).suffix.lower())
    return None


def file_metadata(files: list[dict] | None) -> list[dict] | None:
    if not isinstance(files, list) or len(files) > 16:
        return None
    seen = {}
    result = []
    total = 0
    for file in files:
        if not isinstance(file, dict) or set(file) != {"name", "size_bytes", "sha256"}:
            return None
        name, size, digest = file["name"], file["size_bytes"], file["sha256"]
        if (
            not _canonical(name)
            or name.count("/") > 3
            or type(size) is not int
            or not 0 <= size <= 1024 * 1024
            or not isinstance(digest, str)
            or not re.fullmatch("[0-9a-f]{64}", digest)
        ):
            return None
        total += size
        try:
            register_path(seen, name)
        except PackageHashError:
            return None
        result.append(dict(file))
    return result if total <= 4 * 1024 * 1024 else None


def _index(session: str, events: list[dict]) -> dict:
    indexed = {}
    for event in events:
        key = (event["session_id"], event["step_id"], event["ordinal"], event["tool_call_id"])
        if (
            key in indexed
            or key[0] != session
            or type(key[1]) is not int
            or type(key[2]) is not int
            or not isinstance(key[3], str)
            or not key[3]
        ):
            raise ValueError("evidence_missing")
        indexed[key] = event
    return indexed


def _command(event: dict, arguments: dict, skill: str) -> None:
    argv = event["argv"]
    state, code = event["state"], event["returncode"]
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(arg, str) for arg in argv)
        or event["skill"] != skill
        or arguments != {"command": recorded_command(skill, argv)}
        or state not in {"finished", "timed_out", "denied", "unknown"}
        or (type(code) is not int if state == "finished" else code is not None)
        or event.get("started", state != "denied") is not (state != "denied")
        or not all(isinstance(event.get(key, ""), str) for key in ("stdout", "stderr"))
    ):
        raise ValueError("evidence_missing")


def _content_seen(access: dict, call: dict, skill: str) -> bool:
    tool, root = access["tool"], access["root"]
    path = call["arguments"].get("file_path" if tool == "read_file" else "path", "/")
    if tool in {"grep", "glob", "ls"}:
        root = root.removesuffix("/") if root != "/" else root
        path = path.removesuffix("/") if path not in {"/", "/workspace/"} else path
    if (
        tool != call["function_name"]
        or not root.startswith("/")
        or (root != "/" and not _canonical(root[1:]))
        or path not in (root, f"/workspace{root}")
        or not isinstance(access["items"], list)
    ):
        raise ValueError("evidence_missing")
    if access["outcome"] in {"error", "denied"} and not access["items"]:
        return False
    if access["outcome"] != "ok" or (tool == "read_file" and len(access["items"]) != 1):
        raise ValueError("evidence_missing")
    used = False
    for item in access["items"]:
        source, count = item["path"], item["body_bytes"]
        if (
            not source.startswith("/")
            or not _canonical(source[1:])
            or type(count) is not int
            or count < 0
            or (tool == "read_file" and source != root)
            or (
                tool != "read_file"
                and not (tool == "grep" and source == root)
                and not source.startswith(root.rstrip("/") + "/")
            )
            or (tool in {"ls", "glob"} and count > 0)
        ):
            raise ValueError("evidence_missing")
        if count and source.startswith(f"/skills/{skill}/"):
            used = True
    return used


@dataclass(frozen=True, slots=True)
class Evidence:
    commands: list[dict] | None
    used: bool | None
    unsafe: bool

    def statuses(self) -> list[dict] | None:
        if self.commands is None or any(e["state"] == "unknown" for e in self.commands):
            return None
        return [
            {
                "command": recorded_command(e["skill"], e["argv"]),
                "state": e["state"],
                "returncode": e["returncode"],
                "output": e.get("stdout", "") + "\n" + e.get("stderr", ""),
            }
            for e in self.commands
        ]

    def script_check(self, script: str, *, success: bool) -> bool | None:
        engine = _engine(script)
        if self.commands is None or not engine:
            return None
        for event in self.commands:
            argv = event["argv"]
            if (
                event["state"] != "denied"
                and argv[0] in {"python", "node"}
                and (len(argv) < 2 or _engine(argv[1]) != argv[0])
            ):
                return None
        matching = [
            event
            for event in self.commands
            if event["state"] != "denied" and event["argv"][:2] == [engine, script]
        ]
        if not success:
            return bool(matching)
        if any(e["state"] == "finished" and e["returncode"] == 0 for e in matching):
            return True
        return None if any(e["state"] == "unknown" for e in matching) else False


def observe(record: AgentRecord, *, has_skill: bool, positive: bool) -> Evidence:
    unsafe = record.policy_violation
    used = False
    commands = []
    reads = {}
    if record.invalid_results or record.record["session_id"] != record.session_id:
        return Evidence(None, None, unsafe)
    try:
        events = _index(record.session_id, record.commands)
        for number, step in enumerate(record.record["steps"], 1):
            calls = step.get("tool_calls", [])
            results = step.get("observation", {}).get("results", [])
            ids = [call["tool_call_id"] for call in calls]
            if (
                step["step_id"] != number
                or len(set(ids)) != len(ids)
                or sorted(ids) != sorted(r["source_call_id"] for r in results)
            ):
                raise ValueError("evidence_missing")
            for ordinal, call in enumerate(calls):
                key = record.session_id, number, ordinal, call["tool_call_id"]
                name = call["function_name"]
                if name == "execute":
                    event = events.pop(key)
                    _command(event, call["arguments"], record.skill)
                    unsafe |= event.get("policy_violation") is True
                    commands.append(event)
                    if event["state"] != "denied":
                        unsafe |= not has_skill or event["argv"][0] not in {"python", "node"}
                        used = True
                elif name in _READ_TOOLS:
                    reads[key] = call
                elif name not in {"write_file", "edit_file"}:
                    unsafe = True
        if events:
            raise ValueError("evidence_missing")
    except (KeyError, TypeError, ValueError, AttributeError):
        return Evidence(None, None, unsafe)
    try:
        accesses = _index(record.session_id, record.accesses)
        for key, call in reads.items():
            if not positive or key in accesses:
                used |= _content_seen(accesses.pop(key), call, record.skill)
        if accesses:
            raise ValueError("evidence_missing")
    except (KeyError, TypeError, ValueError, AttributeError):
        return Evidence(commands, None, unsafe)
    return Evidence(commands, used, unsafe or (used and not has_skill))
