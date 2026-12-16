"""Opt in with RUN_GOAL_SANDBOX_TEST=1 and a dedicated local OpenSandbox configuration."""

import os
import sys
from uuid import uuid4

import pytest

from app.agent_runtime import goal_sandbox_cleanup_provider as cleanup
from app.agent_runtime import goal_sandbox_provider as provider
from app.agent_runtime import skill_sandbox
from app.config import settings
from app.services.goal_sandbox_profile import skill_tree_digest

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_GOAL_SANDBOX_TEST") != "1", reason="needs an isolated OpenSandbox server"
)

_SCRIPT = b"""
import os, stat
from pathlib import Path

assert os.getuid() == os.getgid() == 1000
root = Path.cwd()
for path in (root, root / 'scripts', root / 'scripts/run.py', root / 'label'):
    info = path.stat()
    assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, 0, 0o555)
    assert not os.access(path, os.W_OK)
output = Path('/workspace/outputs')
assert not list(output.iterdir())
checkpoint = Path('/workspace/intermediate/doc')
value = checkpoint.read_bytes() if checkpoint.exists() else b''
value += (root / 'label').read_bytes()
checkpoint.write_bytes(value)
(output / 'result').write_bytes(value)
(output / 'link').symlink_to(checkpoint)
"""


async def test_switching_between_immutable_packages_preserves_only_private_state() -> None:
    assert settings.skill_sandbox_domain.startswith(("127.0.0.1:", "localhost:"))
    assert settings.skill_sandbox_use_server_proxy and settings.skill_sandbox_enabled
    workspace_id = uuid4()
    sandbox = await provider.open_workspace(
        workspace_id=workspace_id,
        action="create",
        provider_id=None,
        timeout_seconds=30,
        retention_seconds=120,
    )
    try:
        for label, expected in [(b"A", b"A"), (b"B", b"AB"), (b"A", b"ABA")]:
            files = [("scripts/run.py", _SCRIPT), ("label", label)]
            await provider.prepare_workspace(
                sandbox, files, new=expected == b"A", skill_hash=skill_tree_digest(files)
            )
            run = await skill_sandbox.run_command(
                sandbox, [sys.executable, "scripts/run.py"], {}, 10
            )
            assert run.returncode == 0 and not run.timed_out, run.stderr
            assert await provider.collect_outputs(sandbox) == {"result": expected}
        recovered = await cleanup.read_completed_outputs(workspace_id, sandbox.id, {"result"})
        assert recovered == {"result": b"ABA"}
    finally:
        try:
            assert await cleanup.delete(workspace_id, sandbox.id, require_match=True)
        finally:
            await sandbox.close()
