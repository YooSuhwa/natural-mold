import asyncio
import hashlib
import json
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import pytest

from app.agent_runtime import evaluation_sandbox, evaluation_sandbox_policy, skill_sandbox
from app.agent_runtime.sandbox_contract import OUTPUT_DIR
from app.config import settings
from app.llm_gateway import transports
from app.skills.intake import rule_grader
from app.skills.package_hash import digest_package_files


def local_dependencies(stack: ExitStack) -> None:
    stack.enter_context(
        patch.object(transports, "chat_model", Mock(side_effect=AssertionError("answer dispatch")))
    )
    stack.enter_context(patch.object(settings, "execution_contract_trials", None))
    stack.enter_context(patch.object(settings, "skill_sandbox_enabled", True))
    stack.enter_context(patch.object(settings, "db_rls_enabled", True))
    stack.enter_context(
        patch.object(skill_sandbox, "evaluation_sandbox_reason", AsyncMock(return_value=None))
    )
    stack.enter_context(patch.object(skill_sandbox, "evaluation_sandbox_enabled", lambda: True))
    stack.enter_context(
        patch.object(evaluation_sandbox_policy, "evaluation_sandbox_enabled", lambda: True)
    )
    stack.enter_context(patch.object(rule_grader, "grader_configured", lambda: True))
    stack.enter_context(patch.object(rule_grader, "grader_available", AsyncMock(return_value=True)))


def model_response(*, command: bool = False) -> httpx.Response:
    message: dict = {"role": "assistant", "content": "done"}
    if command:
        message["tool_calls"] = [
            {
                "id": "run-sales-sum",
                "type": "function",
                "function": {
                    "name": "execute_in_skill",
                    "arguments": json.dumps({"argv": ["python", "scripts/sum.py"]}),
                },
            }
        ]
    choice = {
        "index": 0,
        "finish_reason": "tool_calls" if command else "stop",
        "message": message,
    }
    return httpx.Response(
        200, json={"choices": [choice], "usage": {"prompt_tokens": 13, "completion_tokens": 7}}
    )


class Upload:
    def __init__(self, monkeypatch):
        self.id = str(uuid4())
        self.staged: dict[str, bytes] = {}
        self.files = SimpleNamespace(write_files=self.write, set_permissions=AsyncMock())
        self.commands = SimpleNamespace(run=self.run)
        self.uploaded = asyncio.Event()
        self.resume = asyncio.Event()
        self.launched = False
        self.closed = False
        self.deleted = False
        monkeypatch.setattr(skill_sandbox, "create_evaluation_sandbox", self.create)
        monkeypatch.setattr(skill_sandbox, "cleanup_evaluation_sandbox", self.cleanup)

    async def create(self, workspace, key, timeout_seconds):
        self.workspace = workspace
        self.key = key
        return self

    async def get_info(self):
        metadata = skill_sandbox.evaluation_metadata(
            self.workspace.run_id, self.workspace.trial_id, self.key
        )
        return SimpleNamespace(
            id=self.id, image=SimpleNamespace(image=settings.skill_sandbox_image), metadata=metadata
        )

    async def write(self, entries):
        self.staged.update({entry.path: entry.data for entry in entries})

    def digest(self, directory):
        prefix = directory + "/"
        return digest_package_files(
            sorted(
                (path.removeprefix(prefix), body)
                for path, body in self.staged.items()
                if path.startswith(prefix)
            )
        )

    async def run(self, command, *, opts=None):
        if opts is not None:
            self.launched = True
            pytest.fail("A user command was launched after evaluation conditions changed")
        stdout = []
        if evaluation_sandbox._REQUEST in self.staged:
            request = self.staged[evaluation_sandbox._REQUEST]
            assert json.loads(request)["argv"] == ["python", "scripts/sum.py"]
            hashes = [
                self.digest(skill_sandbox.SKILL_DIR),
                self.digest(evaluation_sandbox._INPUTS),
                self.digest(OUTPUT_DIR),
                hashlib.sha256(request).hexdigest(),
            ]
            stdout.append(SimpleNamespace(text=json.dumps(hashes)))
        return SimpleNamespace(exit_code=0, logs=SimpleNamespace(stdout=stdout))

    async def get_egress_policy(self):
        if evaluation_sandbox._REQUEST in self.staged:
            self.uploaded.set()
            await self.resume.wait()
        return skill_sandbox.network_policy(())

    async def cleanup(self, run_id, trial_id, key, sandbox_id, *, require_match):
        assert (run_id, trial_id) == (self.workspace.run_id, self.workspace.trial_id)
        assert not require_match and (key, sandbox_id) == (self.key, self.id)
        self.deleted = True
        return True

    async def close(self):
        self.closed = True


class RunningCommand(Upload):
    def __init__(self, monkeypatch):
        super().__init__(monkeypatch)
        self.resume.set()
        self.started = asyncio.Event()
        self.interrupted = asyncio.Event()

    async def run(self, command, *, opts=None):
        if opts is None:
            return await super().run(command)
        assert self.uploaded.is_set()
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.interrupted.set()
            raise
