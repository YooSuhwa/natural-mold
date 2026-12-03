"""Verify independent observed ranges and explicit read horizons across two APIs."""

from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from room_http import checked, revoke
from sqlalchemy import select
from timeline_client import command, command_input, post
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room import RoomMemberPeriod
from app.models.room_journal import RoomEvent
from app.models.room_read import RoomReadPosition


async def _state(
    fixture: WorkFixture, thread: str | None = None
) -> tuple[int, list] | None:
    async with fixture.db() as db:
        query = (
            select(RoomReadPosition.last_read_seq, RoomReadPosition.pending)
            .join(RoomMemberPeriod, RoomMemberPeriod.id == RoomReadPosition.period_id)
            .where(
                RoomReadPosition.room_id == fixture.room_id,
                RoomMemberPeriod.user_id == fixture.requester_id,
                RoomReadPosition.thread_id == (UUID(thread) if thread else None),
            )
        )
        row = (await db.execute(query)).tuples().one_or_none()
        return (row[0], row[1]) if row else None


async def verify(fixture: WorkFixture, stack: TimelineStack, _output: Path) -> dict:
    room = fixture.room_id
    history, read = (f"/api/rooms/{room}/{suffix}" for suffix in ("history", "read"))
    peer = replace(fixture, api_base=stack.api_bases[1])
    async with (
        fixture.client("manager") as author,
        fixture.client("requester") as first,
        peer.client("requester") as second,
    ):
        root = (await post(author, room, "첫 글"))["messageId"]
        self_post = (await post(first, room, "내 글"))["messageId"]
        middle, _ = await command(
            author,
            room,
            command_input(
                room,
                "room_post",
                uuid4(),
                text="함께 확인할 부분",
                audience="humans",
                replyToMessageId=root,
                recipientIds=[{"kind": "user", "id": str(fixture.requester_id)}],
            ),
        )
        mid = middle["messageId"]
        late = (await post(author, room, "마지막 글"))["messageId"]
        params = {"read_evidence": True}
        page = (await checked(first, "GET", history, 200, params=params)).json()
        window = page["readWindow"]
        assert (
            set(window["rows"]) == {root, mid, late} and self_post not in window["rows"]
        )
        assert await _state(fixture) is None

        async def check_entry(
            expected: str | None, thread_id: str | None = None
        ) -> None:
            params = {"first_unread": "true", "limit": "1", "bidirectional": "true"}
            if thread_id:
                params["thread"] = thread_id
            before = await _state(fixture, thread_id)
            entry = (await checked(second, "GET", history, 200, params=params)).json()
            assert entry.get("firstUnreadId") == expected
            if expected:
                assert [m["id"] for m in entry["messages"]] == [expected]
            assert await _state(fixture, thread_id) == before

        await check_entry(root)
        await checked(
            first, "GET", history, 422, params={"first_unread": True, "around": root}
        )
        reader_scope = (await checked(first, "GET", f"/api/rooms/{room}", 200)).json()[
            "location_scope"
        ]
        peer_scope = (await checked(second, "GET", f"/api/rooms/{room}", 200)).json()[
            "location_scope"
        ]
        author_scope = (await checked(author, "GET", f"/api/rooms/{room}", 200)).json()[
            "location_scope"
        ]
        assert (
            len(reader_scope) == 64
            and reader_scope == peer_scope
            and reader_scope != author_scope
        )

        def report(w: dict, *ids: str) -> dict:
            return {
                "window": w["token"],
                "observed": [{"messageId": i, "proof": w["rows"][i]} for i in ids],
            }

        async with fixture.db() as db:
            seq = {
                str(k): v
                for k, v in (
                    await db.execute(
                        select(RoomEvent.message_id, RoomEvent.seq).where(
                            RoomEvent.room_id == room,
                            RoomEvent.kind == "message.posted",
                        )
                    )
                ).all()
            }
            joined = (
                await db.scalars(
                    select(RoomMemberPeriod.joined_seq).where(
                        RoomMemberPeriod.room_id == room,
                        RoomMemberPeriod.user_id == fixture.requester_id,
                    )
                )
            ).one()
        await checked(first, "POST", read, 204, json=report(window, late))
        assert await _state(fixture) == (joined, [[seq[mid], seq[late]]])
        await checked(second, "POST", read, 204, json=report(window, root))
        assert await _state(fixture) == (seq[root], [[seq[mid], seq[late]]])
        await check_entry(mid)
        await checked(second, "POST", read, 204, json=report(window, mid))
        await checked(first, "POST", read, 204, json=report(window, root))
        assert await _state(fixture) == (seq[late], [])
        await checked(author, "POST", read, 409, json=report(window, late))
        await checked(
            first,
            "POST",
            read,
            409,
            json={
                **report(window, root),
                "observed": [{"messageId": late, "proof": window["rows"][root]}],
            },
        )
        thread = (
            await checked(first, "GET", history, 200, params={**params, "thread": root})
        ).json()["readWindow"]
        unrelated = (
            await checked(first, "GET", history, 200, params={**params, "thread": late})
        ).json()
        assert "readWindow" not in unrelated
        await checked(
            first, "POST", read, 409, json={**report(thread, root), "threadId": late}
        )
        await checked(
            first, "POST", read, 204, json={**report(thread, root), "threadId": root}
        )
        assert await _state(fixture, root) == (seq[root], [])
        await check_entry(None)
        await check_entry(mid, root)
        await check_entry(None, late)
        new = (await post(author, room, "새 글"))["messageId"]
        await checked(
            second, "POST", read, 204, json={"window": window["token"], "markAll": True}
        )
        assert await _state(fixture) == (seq[late], []) and await _state(
            fixture, root
        ) == (
            seq[root],
            [],
        )
        fresh = (
            await checked(
                second,
                "GET",
                history,
                200,
                params={**params, "around": new, "limit": 1},
            )
        ).json()["readWindow"]
        await checked(second, "POST", read, 204, json=report(fresh, new))
        latest_read = await _state(fixture)
        assert latest_read is not None and latest_read[0] > seq[late]
        await revoke(author, fixture.room_grant_id)
        await checked(second, "POST", read, 404, json=report(fresh, new))
    return {
        "cross_replica": True,
        "read_only_entry_matches_first_visible_unread": True,
        "location_scope_stable_per_recipient": True,
        "gap_closed_in_order": True,
        "own_posts_excluded": True,
        "late_ack_monotonic": True,
        "room_and_thread_independent": True,
        "unfollowed_thread_untracked": True,
        "new_post_after_mark_retained": True,
        "post_revocation": 404,
    }
