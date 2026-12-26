"""Reconcile links written by old workers after upgrading to gw01."""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from app.migrations.tool_call_names import backfill


async def run(*, apply: bool, batch_size: int) -> int:
    engine = create_async_engine(settings.migration_database_url or settings.database_url)
    try:
        async with engine.begin() as db:
            if db.dialect.name == "postgresql":
                await db.execute(text("SET LOCAL app.scope = 'platform'"))
            return await db.run_sync(backfill, apply=apply, batch_size=batch_size)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="기존 에이전트 도구의 호출 이름을 채웁니다.")
    parser.add_argument("--apply", action="store_true", help="이름이 비어 있는 연결만 수정합니다.")
    parser.add_argument("--batch-size", type=int, default=250)
    args = parser.parse_args()
    count = asyncio.run(run(apply=args.apply, batch_size=args.batch_size))
    print(f"{'변경한' if args.apply else '변경할'} 연결 {count}개")
