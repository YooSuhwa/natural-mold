"""Two requesters delegate to the same target concurrently on independent threads."""

# ruff: noqa: S101 -- isolated product acceptance.
import asyncio
from dataclasses import replace
from pathlib import Path

from room_http import checked
from timeline_peer_delegation import verify_turn
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    public, private = await asyncio.gather(
        verify_turn(fx, stack, sender=fx.agent_a, target=fx.agent_c, marker="ALPHA"),
        verify_turn(
            fx,
            stack,
            role="manager",
            sender=fx.agent_b,
            target=fx.agent_c,
            marker="BETA",
        ),
    )
    assert (
        public["parent"] != private["parent"]
        and public["message"] != private["message"]
    )
    for base in stack.api_bases:
        replica = replace(fx, api_base=base)
        for viewer in ("requester", "manager"):
            async with replica.client(viewer) as client:
                page = (
                    await checked(
                        client, "GET", f"/api/rooms/{fx.room_id}/snapshot", 200
                    )
                ).json()
                cards = {item["id"]: item for item in page["assignments"]}
                assert len(cards) == len(page["assignments"])
                for evidence, owner in [(public, "requester"), (private, "manager")]:
                    card = cards[evidence["parent"]]
                    assert card["messageId"] == evidence["message"]
                    exchanges = card.get("peerExchanges", [])
                    if viewer != owner and evidence is private:
                        assert not exchanges and evidence["child"] not in cards
                        continue
                    assert len(exchanges) == 1 and exchanges[0]["replied"]
                    assert exchanges[0]["recipient"]["id"] == str(fx.agent_c)
                    marker = "ALPHA" if evidence is public else "BETA"
                    assert (
                        "question" not in exchanges[0] and "reply" not in exchanges[0]
                    )
                    scoped = (
                        await checked(
                            client,
                            "GET",
                            f"/api/rooms/{fx.room_id}/history",
                            200,
                            params={
                                "thread": evidence["message"],
                                "around": evidence["message"],
                            },
                        )
                    ).json()
                    (thread_card,) = [
                        a
                        for a in scoped["assignments"]
                        if a["id"] == evidence["parent"]
                    ]
                    (transcript,) = thread_card["peerExchanges"]
                    assert transcript["question"] == f"E2E_ROOM_PEER_COUNT {marker}"
                    assert transcript.get("reply") == (
                        f"Reviewed {marker}." if owner == viewer else None
                    )
                    assert exchanges[0].get("detailAssignmentId") == (
                        evidence["child"] if viewer == owner else None
                    )
    return {
        "requesters": 2,
        "parallel_requests": 2,
        "worker_runs": 6,
        "verified_replies": 2,
        "replicas": 2,
        "private_summaries_leaked": 0,
    }
