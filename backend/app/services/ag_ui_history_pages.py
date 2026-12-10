"""Page across whole turns on the authorized, selected checkpoint transcript."""

from bisect import bisect_left

from app.schemas.ag_ui_snapshot import AgUiHistoryPage, AgUiSnapshot
from app.schemas.conversation_graph_input import INBOX_STEER_AUTHOR, STEER_AUTHOR
from app.services.ag_ui_read_target import snapshot_required


def _whole_history(snapshot: AgUiSnapshot, before: str | None) -> AgUiHistoryPage:
    if before is not None:
        raise snapshot_required()
    return AgUiHistoryPage(history=snapshot)


def history_page(snapshot: AgUiSnapshot, *, before: str | None, turns: int) -> AgUiHistoryPage:
    """Keep timeline IDs and split only where every activity has a turn owner."""
    if (
        not snapshot.checkpoint_id
        or snapshot.active_run_id
        or snapshot.failed_physical_run_id
        or snapshot.interrupts
        or snapshot.subagents
        or snapshot.approval_decisions
        or not snapshot.display
        or any(
            link.sibling_checkpoint_ids or link.subagent_run_id for link in snapshot.message_links
        )
    ):
        return _whole_history(snapshot, before)

    links = {link.message_id: link for link in snapshot.message_links}
    roots: list[str] = []
    starts: list[int] = []
    positions: dict[str, int] = {}
    owners: dict[str, int] = {}
    for message in snapshot.messages:
        if message.role == "activity":
            continue
        if message.role == "tool" or (message.role == "assistant" and message.tool_calls):
            return _whole_history(snapshot, before)
        link = links.get(message.id)
        if link is None or link.parent_message_id != (roots[-1] if roots else None):
            return _whole_history(snapshot, before)
        index = len(roots)
        if message.role == "user" and message.name not in (STEER_AUTHOR, INBOX_STEER_AUTHOR):
            starts.append(index)
        positions[message.id] = index
        if link.physical_run_id and message.role == "assistant":
            owners[link.physical_run_id] = index
        roots.append(message.id)

    if (
        not starts
        or starts[0] != 0
        or roots[-1] != snapshot.active_tip_message_id
        or (before is None and len(starts) <= turns)
    ):
        return _whole_history(snapshot, before)
    end = len(roots)
    if before is not None:
        end = positions.get(before, -1)
        if end <= 0 or end not in starts:
            raise snapshot_required()
    first = starts[max(0, bisect_left(starts, end) - turns)]
    included: set[str] = set()
    messages = []
    for message in snapshot.messages:
        index = positions.get(message.id)
        if index is None:
            link = links.get(message.id)
            if link is None:
                return _whole_history(snapshot, before)
            index = positions.get(link.parent_message_id or "")
            if index is None:
                if link.parent_message_id:
                    return _whole_history(snapshot, before)
                index = owners.get(link.physical_run_id or "")
            if index is None:
                return _whole_history(snapshot, before)
        if first <= index < end:
            included.add(message.id)
            messages.append(message)
    page_links = [
        link.model_copy(update={"parent_message_id": None})
        if link.message_id == roots[first]
        else link
        for link in snapshot.message_links
        if link.message_id in included
    ]
    ids = {link.ui_message_id for link in page_links}
    display = snapshot.display.model_copy(
        update={"messages": [row for row in snapshot.display.messages if str(row.id) in ids]}
    )
    return AgUiHistoryPage(
        history=snapshot.model_copy(
            update={
                "messages": messages,
                "message_links": page_links,
                "active_tip_message_id": roots[end - 1],
                "display": display,
                "cursor": None if before is not None else snapshot.cursor,
            }
        ),
        before=before,
        older_cursor=roots[first] if first else None,
        older_tip_message_id=roots[first - 1] if first else None,
    )
