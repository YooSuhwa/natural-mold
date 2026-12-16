"""Loss-checked foreground execution for the personal Docker image's execd 1.1.0."""

import asyncio
import base64
import hashlib
import shlex

from opensandbox import Sandbox
from opensandbox.models.execd import (
    ExecutionComplete,
    ExecutionError,
    ExecutionHandlers,
    ExecutionInit,
    OutputMessage,
    RunCommandOpts,
)

from app.agent_runtime.skill_sandbox import SkillRunResult, SkillSandboxError

# Runs as the same unprivileged UID as the skill. Drain both pipes through EOF,
# including unterminated lines. Short ASCII frames avoid execd's line splitting
# and UTF-8 decoding. Only the launcher, never the child's text, emits a receipt.
_LAUNCHER = """
import base64, hashlib, os, selectors, subprocess, sys
child = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
digest = hashlib.sha256()
with selectors.DefaultSelector() as selector:
    selector.register(child.stdout, selectors.EVENT_READ, b'O')
    selector.register(child.stderr, selectors.EVENT_READ, b'E')
    while selector.get_map():
        for key, _ in selector.select():
            data = os.read(key.fd, 6144)
            if not data:
                selector.unregister(key.fd)
                continue
            frame = key.data + base64.b64encode(data) + b'\\n'
            digest.update(frame)
            sys.stdout.buffer.write(frame)
            sys.stdout.buffer.flush()
code = child.wait()
code = code if code >= 0 else 128 - code
print('=' + digest.hexdigest() + ':' + str(code), flush=True)
sys.exit(code)
"""

_INCOMPLETE = "Could not verify the complete skill output."


async def run_verified(
    sandbox: Sandbox, argv: list[str], opts: RunCommandOpts, timeout_seconds: float
) -> SkillRunResult:
    """Skip only the trailing HTTP grace period. Never replay a command."""
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    streams = {"O": bytearray(), "E": bytearray()}
    digest = hashlib.sha256()
    expected_code: int | None = None
    finished = False
    job_id: str | None = None

    async def init(event: ExecutionInit) -> None:
        nonlocal job_id
        job_id = event.id

    def check_ready() -> None:
        # execd may deliver its terminal event before the final output.
        if finished and expected_code is not None and not ready.done():
            ready.set_result(None)

    async def output(message: OutputMessage) -> None:
        nonlocal expected_code
        line = message.text
        if message.is_error or expected_code is not None or not line:
            raise SkillSandboxError(_INCOMPLETE)
        if line[0] in streams:
            try:
                data = base64.b64decode(line[1:], validate=True)
            except ValueError as exc:
                raise SkillSandboxError(_INCOMPLETE) from exc
            streams[line[0]].extend(data)
            digest.update((line + "\n").encode("ascii"))
            return
        receipt, _, exit_code = line.partition(":")
        if receipt != "=" + digest.hexdigest() or not exit_code.isdecimal() or len(exit_code) > 3:
            raise SkillSandboxError(_INCOMPLETE)
        expected_code = int(exit_code)
        check_ready()

    async def terminal(event: ExecutionComplete | ExecutionError) -> None:
        nonlocal finished
        finished = True
        check_ready()

    handlers = ExecutionHandlers(
        on_init=init,
        on_stdout=output,
        on_stderr=output,
        skip_accumulation=True,
        on_execution_complete=terminal,
        on_error=terminal,
    )
    command = shlex.join(["exec", "python", "-I", "-S", "-c", _LAUNCHER, *argv])
    started = loop.time()
    request = asyncio.create_task(sandbox.commands.run(command, opts=opts, handlers=handlers))
    try:
        await asyncio.wait((request, ready), return_when=asyncio.FIRST_COMPLETED)
        if not request.done() and job_id:
            status = await sandbox.commands.get_command_status(job_id)
            if status.id != job_id or status.running is not False or status.exit_code is None:
                raise SkillSandboxError(_INCOMPLETE)
            code = status.exit_code
            if request.done():
                await request
        else:
            result = await request
            code = result.exit_code
        timed_out = (code is None or code < 0) and loop.time() - started >= timeout_seconds
        if not timed_out and (not ready.done() or not job_id or code != expected_code):
            raise SkillSandboxError(_INCOMPLETE)
        return SkillRunResult(
            stdout=streams["O"].decode(errors="replace"),
            stderr=streams["E"].decode(errors="replace"),
            returncode=None if timed_out else code,
            timed_out=timed_out,
        )
    finally:
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
