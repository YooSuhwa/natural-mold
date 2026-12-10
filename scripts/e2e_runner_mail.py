"""Run a loopback-only Mailpit instance for the account email browser journey."""

import re
import time
from urllib.error import URLError
from urllib.request import urlopen

from postgres_runner_runtime import (
    OWNER_LABEL,
    OwnedContainer,
    inspect_identity,
    run_command,
)

_IMAGE = "axllent/mailpit:v1.34.1"
ACCOUNT_MAIL_SPEC = "e2e/account-mail.spec.ts"


def _port(owner: OwnedContainer, target: int) -> int:
    result = run_command(["docker", "port", owner.name, f"{target}/tcp"], timeout=20)
    match = re.fullmatch(r"127\.0\.0\.1:(\d+)", result.stdout.strip())
    if result.returncode != 0 or match is None:
        raise RuntimeError("mailpit_unsafe_port")
    return int(match[1])


def start_test_inbox(owner: OwnedContainer, frontend_port: str) -> dict[str, str]:
    result = run_command(
        [
            "docker",
            "run",
            "-d",
            "--name",
            owner.name,
            "--label",
            f"{OWNER_LABEL}={owner.owner_token}",
            "--publish",
            "127.0.0.1::8025",
            "--publish",
            "127.0.0.1::1025",
            _IMAGE,
        ],
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError("mailpit_start_failed")
    owner.container_id = result.stdout.strip()
    if inspect_identity(owner.container_id) != (owner.container_id, owner.owner_token):
        raise RuntimeError("mailpit_ownership_changed")
    inbox_port = _port(owner, 8025)
    smtp_port = _port(owner, 1025)
    url = f"http://127.0.0.1:{inbox_port}"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{url}/api/v1/messages", timeout=1) as response:
                if response.status == 200:
                    return {
                        "E2E_ACCOUNT_INBOX": url,
                        "ACCOUNT_MAIL_SIGNUP_ENABLED": "true",
                        "ACCOUNT_MAIL_BOOTSTRAP": "true",
                        "ACCOUNT_MAIL_LOCAL_SMTP_PORT": str(smtp_port),
                        "ACCOUNT_MAIL_TEST_RECIPIENT": "operator-mail@example.com",
                        "ACCOUNT_PUBLIC_ORIGIN": f"http://localhost:{frontend_port}",
                        "RESEND_FROM": "Moldy <noreply@example.com>",
                    }
        except URLError:
            time.sleep(0.1)
    raise RuntimeError("mailpit_unavailable")
