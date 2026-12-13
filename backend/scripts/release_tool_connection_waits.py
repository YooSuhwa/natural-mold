"""Release every active tool connection wait (rollout "되돌리기").

Run it after turning ``tool_connection_wait_enabled`` off, and before turning
``tool_connection_card_enabled`` off; it warns when the wait flag is still on where it
runs, because new sends can wait again until the flag is off in every process. Every
active wait ends as ``released`` with ``continuation="rolled_back"``, ``continuing`` ones
included; no row is deleted. The API and the AG-UI snapshot hide rolled-back waits, so no
wait card is left behind:

* input: the input stays queued; the queue recovery runs it into the stage 1 card, and a
  failure there opens no new wait even while the flag is on.
* retry: the failed message shows its stage 1 card again.
* checkpoint: the run stays interrupted and its card answers with a retry.

Each wait takes its conversation execution lock first, so it never overlaps a
submission in progress; a submission that commits later rolls back on its lease check.

Usage::

    uv run python scripts/release_tool_connection_waits.py --dry-run
    uv run python scripts/release_tool_connection_waits.py
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence

import anyio

from app.credentials import connection_requirements as requirements
from app.services import tool_connection_wait_cleanup as cleanup

logger = logging.getLogger(__name__)


async def _run(args: argparse.Namespace) -> None:
    if requirements.wait_enabled():
        logger.warning(
            "tool_connection_wait_enabled is still on: new sends can wait again until it is "
            "off in every process; turn it off, then run this command again"
        )
    if args.dry_run:
        logger.info(
            "would release %d active tool connection wait(s)", len(await cleanup.active_waits())
        )
        return
    released = await cleanup.release_all_waits()
    logger.info("released %d tool connection wait(s)", released)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Release every active tool connection wait (continuation=rolled_back).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Count active waits only.")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    anyio.run(_run, _build_parser().parse_args(argv))


if __name__ == "__main__":
    main()
