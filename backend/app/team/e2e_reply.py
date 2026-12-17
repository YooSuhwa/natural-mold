"""One-shot reply barrier for an owned live E2E conversation, outside SQL sessions."""

import asyncio
import os
from pathlib import Path
from uuid import UUID

from sqlalchemy.engine import make_url

from app.chat_recovery.fence import RunFence
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings


def live_root() -> Path | None:
    owned = os.getenv("MOLDY_TEST_RUN_ROOT")
    if not (
        owned
        and Path(owned).is_absolute()
        and settings.app_env == "dev"
        and settings.e2e_seed_user_enabled
        and settings.e2e_test_helpers_enabled
        and not settings.e2e_scripted_model_enabled
        and os.getenv("E2E_PROJECT") == "live-manual"
        and os.getenv("E2E_LANE") == "live"
    ):
        return None
    url = make_url(settings.database_url)
    if url.host not in ("127.0.0.1", "localhost") or not (url.database or "").startswith(
        "moldy_e2e_live_"
    ):
        return None
    return Path(owned).resolve()


async def before_reply(fence: RunFence, question: UUID) -> None:
    root = live_root()
    if root is None:
        return
    from app.seed.e2e_scope import E2E_ORG_ID, E2E_TENANT_ID

    if (fence.tenant.org_id, fence.tenant.tenant_id) != (E2E_ORG_ID, E2E_TENANT_ID):
        return
    path = root / f"reply-{fence.conversation_id}"
    if not path.is_dir() or path.is_symlink():
        return
    try:
        nonce = UUID((path / "armed").read_text())
        key = f"{nonce}-{fence.run_id}-{question}"
        async with asyncio.timeout(45):
            while not (path / f"{key}.pause").is_file():
                if not path.exists():
                    raise ToolRecoveryBlocked("team_control_missing")
                await asyncio.sleep(0.05)
            armed = path / "armed"
            if armed.read_text() != str(nonce) or any(
                (path / f"{key}.{suffix}").exists() for suffix in ("ack", "release", "done")
            ):
                raise ToolRecoveryBlocked("team_control_stale")
            armed.rename(path / f"{key}.ack")
            while not (path / f"{key}.release").is_file():
                if not path.exists():
                    raise ToolRecoveryBlocked("team_control_missing")
                await asyncio.sleep(0.05)
            (path / f"{key}.release").rename(path / f"{key}.done")
    except (OSError, ValueError, TimeoutError) as exc:
        raise ToolRecoveryBlocked("team_control_missing") from exc
