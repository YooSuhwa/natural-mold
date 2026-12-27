from __future__ import annotations

import json
import shlex
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any


def recorded_command(skill: str, argv: list[str]) -> str:
    return f"cd /workspace/skills/{shlex.quote(skill)} && {shlex.join(argv)}"


def _tool_call(call: dict, skill: str) -> dict:
    name = call["name"]
    args = deepcopy(call["args"])
    if name == "execute_in_skill":
        name = "execute"
        argv = args.get("argv")
        directory = args.get("skill_directory", f"/skills/{skill}")
        if (
            isinstance(argv, list)
            and all(isinstance(arg, str) for arg in argv)
            and isinstance(directory, str)
            and directory.rstrip("/") in {skill, f"/skills/{skill}"}
        ):
            args = {"command": recorded_command(skill, argv)}
        else:
            args = {"rejected": True}
    elif name in {"ls", "read_file", "glob", "grep", "write_file", "edit_file"}:
        for key in ("path", "file_path"):
            path = args.get(key)
            if isinstance(path, str) and path.startswith("/skills/"):
                args[key] = f"/workspace{path}"
    return {"tool_call_id": call["id"], "function_name": name, "arguments": args}


@dataclass(slots=True)
class AgentRecord:
    session_id: str
    skill: str
    user_input: str | dict = field(repr=False)
    commands: list[dict] = field(default_factory=list, repr=False)
    accesses: list[dict] = field(default_factory=list, repr=False)
    policy_violation: bool = False
    record: dict[str, Any] = field(init=False, repr=False)
    invalid_results: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        message = self.user_input
        if not isinstance(message, str):
            message = json.dumps(message, ensure_ascii=False, sort_keys=True)
        self.record = {
            "schema_version": "ATIF-v1.2",
            "session_id": self.session_id,
            "agent": {"name": "moldy", "version": "moldy-agent-1"},
            "steps": [{"step_id": 1, "source": "user", "message": message}],
        }

    def add_step(self, message: str, calls: Sequence[dict] = ()) -> int:
        steps = self.record["steps"]
        step_id = len(steps) + 1
        step: dict[str, Any] = {"step_id": step_id, "source": "agent", "message": message}
        if calls:
            step["tool_calls"] = [_tool_call(call, self.skill) for call in calls]
            step["observation"] = {"results": []}
            ids = [item["tool_call_id"] for item in step["tool_calls"]]
            if any(not call_id for call_id in ids) or len(set(ids)) != len(ids):
                self.invalid_results = True
        steps.append(step)
        return step_id

    def add_result(
        self,
        step_id: int,
        ordinal: int,
        tool_call_id: str,
        content: str,
        *,
        is_error: bool = False,
    ) -> None:
        steps = self.record["steps"]
        if not 2 <= step_id <= len(steps):
            self.invalid_results = True
            return
        step = steps[step_id - 1]
        ids = [item["tool_call_id"] for item in step.get("tool_calls", [])]
        if not 0 <= ordinal < len(ids) or ids[ordinal] != tool_call_id:
            self.invalid_results = True
            return
        results = step["observation"]["results"]
        if any(item["source_call_id"] == tool_call_id for item in results):
            self.invalid_results = True
            return
        results.append(
            {
                "source_call_id": tool_call_id,
                "content": content,
                "extra": {"tool_result_is_error": is_error},
            }
        )
        results.sort(key=lambda item: ids.index(item["source_call_id"]))

    def for_storage(self) -> dict:
        record = deepcopy(self.record)
        for step in record["steps"]:
            hidden = set()
            for call in step.get("tool_calls", ()):
                name = call["function_name"]
                if name in {"read_file", "grep", "write_file", "edit_file"}:
                    hidden.add(call["tool_call_id"])
                if name in {"write_file", "edit_file"}:
                    call["arguments"] = {
                        key: value
                        for key, value in call["arguments"].items()
                        if key in {"file_path", "path"}
                    }
            for item in step.get("observation", {}).get("results", ()):
                if item["source_call_id"] in hidden:
                    item["content"] = ""
        return record
