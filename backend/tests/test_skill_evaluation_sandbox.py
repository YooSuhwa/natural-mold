from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from opensandbox.exceptions import SandboxApiException, SandboxError, SandboxException
from opensandbox.models.sandboxes import NetworkPolicy
from sqlalchemy import select

from app import config, sandbox_controls
from app.agent_runtime import evaluation_sandbox as runtime
from app.agent_runtime import evaluation_sandbox_policy as policy
from app.agent_runtime import skill_executor, skill_sandbox
from app.agent_runtime.sandbox_contract import SkillSandboxError
from app.exceptions import AppError
from app.marketplace.skill_runtime import ResolvedCredential
from app.models.audit_event import AuditEvent
from tests.conftest import TestSession
from tests.evaluation_command_trial import CommandTrial

_IMAGE = "sha256:" + "f" * 64


@pytest.mark.parametrize(
    ("argv", "allowed"),
    [
        (["python", "scripts/report.py", "one value", "/workspace/inputs/data.csv"], True),
        (["node", "scripts/data/convert.js", "--out=/workspace/outputs/test"], True),
        (["node", "scripts/report.mjs"], True),
        (["node", "scripts/report.cjs"], True),
        (["python", "scripts/missing.py"], False),
        (["node", "scripts/report.py"], False),
        (["python", "-c", "print(0)"], False),
        (["python", "scripts/report.py", ">"], False),
        (["python", "scripts/report.py", "&&"], False),
        (["python", "scripts/report.py", "|"], False),
        (["python", "scripts/report.py", "$OUTPUTS_DIR"], False),
        (["python", "scripts/report.py", "--out=../other"], False),
        (["python", "scripts/report.py", "https://example.invalid"], False),
        (["python", "scripts/report.py", "--output=/outside"], False),
        (["python", "scripts/report.py", "a" * 8192], False),
        (["python", "scripts/./report.py"], False),
        (["python", "scripts/.hidden.py"], False),
        (["python", "report.py"], False),
        (["sh", "scripts/example.sh"], False),
        (["curl", "https://example.invalid"], False),
    ],
)
def test_only_inspected_scripts_and_literal_argv_are_eligible(argv, allowed):
    scripts = (
        "scripts/report.py",
        "scripts/report.mjs",
        "scripts/report.cjs",
        "scripts/data/convert.js",
        "scripts/example.sh",
        "scripts/./report.py",
        "scripts/.hidden.py",
        "report.py",
    )
    assert skill_sandbox.valid_evaluation_command(argv, scripts) is allowed


async def test_readiness_checks_only_public_capabilities(monkeypatch):
    monkeypatch.setenv("SKILL_SANDBOX_IMAGE", _IMAGE)
    monkeypatch.setenv("SKILL_SANDBOX_API_KEY", "synthetic-value")
    monkeypatch.delenv("SKILL_SANDBOX_ENABLED", raising=False)
    monkeypatch.setenv("SKILL_SANDBOX_DOMAIN", "sandbox.invalid:8090")
    profile = {
        "image_fingerprint": hashlib.sha256(_IMAGE.encode()).hexdigest(),
        "engines": ["python"],
    }

    def health(request):
        assert request.url == "http://sandbox.invalid:8090/health"
        assert not any("synthetic-value" in value for value in request.headers.values())
        return httpx.Response(200, json={"status": "healthy", "evaluation": profile})

    @asynccontextmanager
    async def client(*, environment_proxies, **kwargs):
        assert not environment_proxies
        async with httpx.AsyncClient(transport=httpx.MockTransport(health)) as http:
            yield http

    def forbidden_key_access(self):
        raise AssertionError("availability must never read a secret")

    ready = config._load_settings()
    monkeypatch.setenv("SKILL_SANDBOX_ENABLED", "false")
    disabled = config._load_settings()
    monkeypatch.setenv("SKILL_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("SKILL_SANDBOX_API_KEY", "")
    missing = config._load_settings()
    monkeypatch.setattr(
        config.Settings, "skill_sandbox_api_key", property(forbidden_key_access), raising=False
    )
    monkeypatch.setattr(policy, "outbound_http_client", client)
    monkeypatch.setattr(policy, "settings", ready)
    assert await skill_sandbox.evaluation_sandbox_reason(()) == "no_script"
    assert (
        await skill_sandbox.evaluation_sandbox_reason(("scripts/main.rb",)) == "unsupported_skill"
    )
    assert await skill_sandbox.evaluation_sandbox_available(("scripts/main.py",))
    assert (
        await skill_sandbox.evaluation_sandbox_reason(("scripts/main.js",)) == "unsupported_skill"
    )
    profile["engines"] = ["python", "node"]
    assert await skill_sandbox.evaluation_sandbox_available(("scripts/main.js",))
    profile["image_fingerprint"] = "changed"
    assert (
        await skill_sandbox.evaluation_sandbox_reason(("scripts/main.py",)) == "sandbox_unavailable"
    )
    profile["image_fingerprint"] = hashlib.sha256(_IMAGE.encode()).hexdigest()
    for unavailable in [disabled, missing]:
        monkeypatch.setattr(policy, "settings", unavailable)
        assert not await skill_sandbox.evaluation_sandbox_available()
    monkeypatch.setattr(policy, "settings", ready)
    monkeypatch.setattr(sandbox_controls, "override", lambda: SimpleNamespace(enabled=False))
    assert not await skill_sandbox.evaluation_sandbox_available()
    monkeypatch.setattr(sandbox_controls, "override", lambda: None)
    assert await skill_sandbox.evaluation_sandbox_available()


class Simulation(CommandTrial):
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch):
        super().__init__(root, monkeypatch)
        self.key: UUID | None = None
        self.policy = skill_sandbox.network_policy(())
        self.provider_id = str(uuid4())
        self.uploaded = False
        self.launched = asyncio.Event()
        self.finish = asyncio.Event()
        self.finish.set()
        self.exit_code: int | None = 0
        self.lost_receipt = False
        self.retained = False
        self.first_error: SandboxException | None = None
        self.closed = False
        monkeypatch.setattr(config.settings, "skill_sandbox_enabled", True)
        monkeypatch.setattr(config.settings, "skill_sandbox_image", _IMAGE)
        monkeypatch.setattr(config.settings, "_skill_sandbox_key_configured", True)
        monkeypatch.setattr(skill_sandbox, "create_evaluation_sandbox", self.create)
        monkeypatch.setattr(skill_sandbox, "cleanup_evaluation_sandbox", self.cleanup)
        monkeypatch.setattr(runtime, "_stage", self.upload)
        monkeypatch.setattr(runtime, "collect_outputs", self.collect)
        monkeypatch.setattr(skill_executor, "_run_on_host", self.host)

    async def host(self, *args, **kwargs):
        pytest.fail("evaluation used the host runtime")

    async def create(self, workspace, key, timeout_seconds):
        assert self.pending[key] is None
        if self.first_error:
            error, self.first_error = self.first_error, None
            raise error
        self.key = key
        return SimpleNamespace(
            id=self.provider_id,
            get_info=self.info,
            get_egress_policy=self.egress,
            commands=SimpleNamespace(run=self.run),
            close=self.close,
        )

    async def info(self):
        assert self.key is not None
        return SimpleNamespace(
            id=self.provider_id,
            image=SimpleNamespace(image=_IMAGE),
            metadata=skill_sandbox.evaluation_metadata(self.run_id, self.trial_id, self.key),
        )

    async def egress(self):
        return self.policy

    async def upload(self, sandbox, workspace, argv, timeout_seconds):
        assert self.key and self.pending[self.key] == sandbox.id
        self.uploaded = True

    async def run(self, command, *, opts):
        assert self.uploaded
        assert command == runtime._RUN and "first value" not in command
        assert opts.uid == opts.gid == 1000
        assert opts.working_directory == "/workspace/skill"
        self.launched.set()
        await self.finish.wait()
        if self.lost_receipt:
            raise SandboxException("synthetic provider interruption")
        receipt = json.dumps(
            [
                datetime.now(UTC).isoformat(),
                self.exit_code,
                base64.b64encode(b"synthetic success").decode(),
                "",
            ]
        )
        return SimpleNamespace(
            exit_code=0, error=None, logs=SimpleNamespace(stdout=[SimpleNamespace(text=receipt)])
        )

    async def collect(self, sandbox, *, evaluation):
        assert evaluation
        return {"file.bin": b"\xff"}

    async def cleanup(self, run_id, trial_id, key, sandbox_id, *, require_match):
        assert run_id == self.run_id and trial_id == self.trial_id
        assert require_match is (sandbox_id is None)
        if sandbox_id is None:
            return False
        assert key == self.key and sandbox_id == self.provider_id
        return not self.retained

    async def close(self):
        self.closed = True


@pytest.fixture
def trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Simulation:
    return Simulation(tmp_path, monkeypatch)


@pytest.mark.parametrize("audit_kind", ["skill_evaluation", "skill_evaluation.agent"])
async def test_text_execution_remains_unavailable_for_all_evaluations(trial, audit_kind):
    trial.ctx.audit_kind = audit_kind
    tool = skill_executor._create_skill_execute_tool(trial.ctx)
    result = await tool.ainvoke(
        {"skill_directory": f"/skills/{trial.slug}", "command": "python scripts/run.py"}
    )
    assert result == "Error: test_approval_required"
    assert not trial.launched.is_set()


@pytest.mark.parametrize(
    "reason",
    [
        "without_skill",
        "approval",
        "credentials",
        "network",
        "external",
        "synthetic",
        "invalid_timeout",
        "wrong_run",
    ],
)
async def test_policy_denials_do_not_reach_host_or_sandbox(trial, reason, monkeypatch):
    def unexpected_dns(*args, **kwargs):
        pytest.fail("a network request was resolved on the host")

    monkeypatch.setattr("socket.getaddrinfo", unexpected_dns)
    command = ["python", "scripts/run.py"]
    if reason == "without_skill":
        trial.has_skill = False
    if reason == "approval":
        trial.descriptor.approval_default = {"mode": "always"}
    if reason == "credentials":
        trial.descriptor.credential_bindings["demo"] = ResolvedCredential(uuid4(), "demo", {}, {})
    if reason == "network":
        trial.descriptor.execution_profile = {"requires_network": True}
    if reason == "external":
        command = ["curl", "https://example.invalid"]
    if reason == "synthetic":
        trial.ctx.audit_kind = "skill_evaluation"
    if reason == "invalid_timeout":
        trial.descriptor.execution_profile = {"timeout_seconds": -1}
    if reason == "wrong_run":
        trial.ctx.run_id = str(uuid4())
    result = await trial.execute(*command)
    assert result["state"] == "denied" and not result["started"]
    assert trial.observations[-1]["returncode"] is None
    assert trial.key is None and not trial.launched.is_set()


@pytest.mark.parametrize(
    ("code", "state", "outcome", "reason"),
    [
        (0, "finished", "success", None),
        (7, "finished", "failure", "nonzero_exit"),
        (None, "timed_out", "failure", "timeout"),
    ],
)
async def test_started_commands_use_exit_evidence_and_keep_safe_audits(
    trial, code, state, outcome, reason
):
    trial.exit_code = code
    result = await trial.execute("python", "scripts/run.py", "first value")
    assert result["started"] and result["started_at"] and result["completed_at"]
    assert result["state"] == state and result["returncode"] == code
    assert result["stdout"] == "synthetic success"
    assert trial.observations[-1]["returncode"] == code
    assert trial.outputs["file.bin"] == b"\xff"
    assert trial.closed and not trial.pending
    async with TestSession() as db:
        event = (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.action == "skill_security.sandbox_run",
                    AuditEvent.run_id == str(trial.run_id),
                )
            )
        ).scalar_one()
        assert (event.outcome, event.reason_code) == (outcome, reason)
        assert event.event_metadata
        assert event.event_metadata["kind"] == "skill_evaluation.agent"
        assert event.event_metadata["sandbox_id"] == trial.provider_id
        details = json.dumps(event.event_metadata)
        for raw in [
            trial.slug,
            "scripts/run.py",
            "first value",
            "synthetic success",
            "no-conversation",
        ]:
            assert raw not in details


@pytest.mark.parametrize(
    "change",
    [
        "cancelled",
        "forbidden",
        "policy_stop",
        "consent_revoked",
        "company_block",
        "forced_approval",
        "deadline",
        "changed_argv",
        "copied_bytes",
    ],
)
async def test_final_authorization_after_upload_is_mandatory(trial, change):
    async def authorize(argv):
        if trial.uploaded:
            if change == "changed_argv":
                argv.append("different")
            elif change == "forced_approval":
                trial.descriptor.approval_default = {"mode": "always"}
            elif change == "copied_bytes":
                trial.changed = True
            else:
                raise AppError(change, "조건이 변경됐어요.", 409)

    trial.hooks = replace(trial.hooks, authorize=authorize)
    reason = None
    try:
        await trial.execute()
    except AppError as error:
        reason = error.code
    assert trial.uploaded and not trial.launched.is_set(), (
        "the command was launched after revocation"
    )
    assert reason == (
        "evaluation_changed"
        if change in {"forced_approval", "copied_bytes", "changed_argv"}
        else change
    )
    assert trial.closed and not trial.pending


@pytest.mark.parametrize(
    "invalid",
    [
        NetworkPolicy(defaultAction="allow", egress=[]),
        NetworkPolicy(egress=[]),
        NetworkPolicy(defaultAction="deny"),
        skill_sandbox.network_policy(("example.invalid",)),
    ],
)
async def test_an_unverified_network_policy_never_runs_a_script(trial, invalid, monkeypatch):
    stage = trial.upload

    async def change(*args):
        await stage(*args)
        trial.policy = invalid

    monkeypatch.setattr(runtime, "_stage", change)
    with pytest.raises(SkillSandboxError, match="^sandbox_error$"):
        await trial.execute()
    assert trial.uploaded and not trial.launched.is_set()
    assert not trial.pending


async def test_pending_deletion_cannot_publish_results(trial):
    trial.retained = True
    with pytest.raises(SkillSandboxError, match="^sandbox_error$"):
        await trial.execute()
    assert trial.observations[-1]["returncode"] == 0
    assert trial.pending[trial.key] == trial.provider_id
    assert trial.closed and not trial.outputs


async def test_missing_acknowledgement_never_retries_a_command(trial):
    trial.lost_receipt = True
    with pytest.raises(SkillSandboxError, match="^sandbox_error$"):
        await trial.execute()
    assert trial.launched.is_set() and trial.closed and not trial.pending
    assert not trial.outputs and not trial.observations


async def test_ambiguous_creation_is_discoverable_but_never_retried(trial):
    trial.first_error = SandboxApiException(status_code=429, error=SandboxError("RATE_LIMIT"))
    with pytest.raises(SkillSandboxError, match="^sandbox_error$"):
        await trial.execute()
    assert not trial.launched.is_set()
    assert trial.pending and next(iter(trial.pending.values())) is None


async def test_only_known_capacity_refusal_can_retry_with_a_new_key(trial):
    trial.first_error = SandboxApiException(status_code=429, error=SandboxError("MOLDY_CAPACITY"))
    assert (await trial.execute())["returncode"] == 0
    assert None in trial.removed.values() and trial.provider_id in trial.removed.values()
    assert not trial.pending


async def test_bind_denial_cleans_the_provider_without_starting(trial):
    trial.hooks = replace(trial.hooks, bind=AsyncMock(return_value=False))
    with pytest.raises(AppError):
        await trial.execute()
    assert not trial.launched.is_set() and trial.closed and not trial.pending


async def test_in_flight_cancellation_reclaims_the_resource(trial):
    trial.finish.clear()
    task = asyncio.create_task(trial.execute())
    async with asyncio.timeout(30):
        await trial.launched.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not trial.pending and trial.provider_id in trial.removed.values()
    assert trial.closed and not trial.outputs


async def test_provider_diagnostics_stay_private_only_during_evaluation(trial, monkeypatch, caplog):
    logger = logging.getLogger("opensandbox.adapters.command_adapter")

    async def failed_provider_call(*args):
        logger.error("ignored synthetic provider response")
        raise SandboxException("ignored synthetic request")

    monkeypatch.setattr(runtime, "_stage", failed_provider_call)
    with pytest.raises(SkillSandboxError, match="^sandbox_error$"):
        await trial.execute()
    logger.warning("ordinary runtime log")
    assert "ignored synthetic" not in caplog.text
    assert "ordinary runtime log" in caplog.text
    assert not trial.pending


async def test_interrupted_reservation_can_be_released_without_creation(trial):
    reserved, complete = asyncio.Event(), asyncio.Event()

    async def reserve(key):
        await trial.reserve(key)
        reserved.set()
        await complete.wait()
        return True

    trial.hooks = replace(trial.hooks, reserve=reserve)
    task = asyncio.create_task(trial.execute())
    async with asyncio.timeout(30):
        await reserved.wait()
        task.cancel()
        complete.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert trial.key is None and not trial.pending
    assert None in trial.removed.values()


async def test_cancel_during_creation_records_provider_before_reclaim(trial):
    binding, complete = asyncio.Event(), asyncio.Event()

    async def bind(key, sandbox_id):
        binding.set()
        await complete.wait()
        return await trial.bind(key, sandbox_id)

    trial.hooks = replace(trial.hooks, bind=bind)
    task = asyncio.create_task(trial.execute())
    async with asyncio.timeout(30):
        await binding.wait()
        task.cancel()
        complete.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not trial.launched.is_set() and not trial.pending
    assert trial.removed[trial.key] == trial.provider_id
