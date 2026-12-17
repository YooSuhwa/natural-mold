"""Count every HTTP attempt independently of an intake's eventual commit."""

import asyncio
import math
from contextlib import suppress
from email.utils import parsedate_to_datetime
from time import time

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from app.database import engine, metadata_sessions, platform_session
from app.exceptions import AppError
from app.models.skill_intake import GitHubRequestWindow

LIMIT = 1000


def limited(seconds):
    return AppError(
        "rate_limit",
        "GitHub 요청 한도를 초과했습니다.",
        429,
        details={"retry_after": str(max(1, math.ceil(seconds)))},
    )


def retry_delay(headers):
    raw = headers.get("retry-after", "")
    delay = 0
    if raw.isascii() and raw.isdigit() and len(raw) <= 10:
        delay = int(raw)
    elif raw:
        with suppress(ValueError, TypeError, OSError, OverflowError):
            delay = parsedate_to_datetime(raw).timestamp() - time()
    reset = headers.get("x-ratelimit-reset", "")
    if (
        headers.get("x-ratelimit-remaining") == "0"
        and reset.isascii()
        and reset.isdigit()
        and len(reset) <= 10
    ):
        delay = max(delay, int(reset) - time())
    return math.ceil(delay) if delay > 0 else 60


async def account(*, pause=0, store=None):
    store = engine if store is None else store
    table = GitHubRequestWindow.metadata.tables[GitHubRequestWindow.__tablename__]
    pg = store.dialect.name == "postgresql"
    # A short independent transaction releases the row before any network I/O.
    try:
        async with (
            asyncio.timeout(5),
            platform_session("skill_intake.github_budget", maker=metadata_sessions(store)) as conn,
            conn.begin(),
        ):
            insert = pg_insert if pg else sqlite_insert
            await conn.execute(
                insert(table)
                .values(id=1, hits=[], resume_at=0)
                .on_conflict_do_nothing(index_elements=["id"])
            )
            row = (await conn.execute(select(table).where(table.c.id == 1).with_for_update())).one()
            current = (
                float(await conn.scalar(text("SELECT extract(epoch FROM clock_timestamp())")))
                if pg
                else time()
            )
            hits = [t for t in row.hits if t > current - 3600]
            resume = max(row.resume_at, current + pause)
            if not pause:
                if len(hits) >= LIMIT:
                    resume = max(resume, min(hits) + 3600)
                if resume > current:
                    raise limited(resume - current)
                hits.append(current)
            await conn.execute(
                update(table).where(table.c.id == 1).values(hits=hits, resume_at=resume)
            )
    except (SQLAlchemyError, TimeoutError, OSError) as exc:
        raise AppError("source_unavailable", "GitHub 요청 한도를 확인할 수 없습니다.", 503) from exc
