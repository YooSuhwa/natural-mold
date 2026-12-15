"""Page across whole turns on the authorized, selected checkpoint transcript."""

from bisect import bisect_left
from dataclasses import dataclass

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


_MAX_WINDOW_RUNS = 8
_MAX_WINDOW_MESSAGES = 48


@dataclass
class HistoryWindow:
    """Page long approval chains only at a verified, completed root-turn boundary."""

    before: str | None
    turns: int
    selected: bool = False
    older_cursor: str | None = None
    older_tip: str | None = None

    def select(self, entries, runs):
        candidates = runs.candidates
        whole = (entries, candidates)
        if len(candidates) <= _MAX_WINDOW_RUNS or runs.independent or not entries:
            return whole
        order = {r.id: i for i, r in enumerate(candidates)}
        if any(
            r.id not in runs.branch_verified
            or r.run_source != "CHAT"
            or (r.is_active and r.id != candidates[-1].id)
            for r in candidates
        ):
            return whole
        if not any(r.source == "resume" for r in candidates):
            return whole
        for i, run in enumerate(candidates):
            if run.source == "resume":
                if not i or run.parent_run_id != candidates[i - 1].id:
                    return whole
            elif run.source not in ("start", "chat") or run.parent_run_id is not None:
                return whole
        boundaries = [(0, 0)]
        last = -1
        for i, (_, msg) in enumerate(entries):
            owner = runs.message_runs.get(msg["id"])
            if owner not in order or order[owner] < last:
                return whole
            pos = order[owner]
            if (
                i
                and pos > last
                and pos > 0
                and candidates[pos].source != "resume"
                and candidates[pos - 1].status == "completed"
                and msg["role"] == "user"
                and msg.get("name") not in (STEER_AUTHOR, INBOX_STEER_AUTHOR)
                and entries[i - 1][1]["role"] == "assistant"
                and not entries[i - 1][1].get("toolCalls")
                and entries[i - 1][1]["id"]
                and len(msg["id"]) <= 512
            ):
                boundaries.append((pos, i))
            last = pos
        end, stop = len(candidates), len(entries)
        if self.before is not None:
            match = next(
                (
                    idx
                    for idx, (_, i) in enumerate(boundaries)
                    if entries[i][1]["id"] == self.before
                ),
                None,
            )
            if not match:
                return whole
            end, stop = boundaries[match]
            boundaries = boundaries[:match]
        start, first = boundaries[-1]
        for index, offset in reversed(boundaries[-self.turns :]):
            if end - index > _MAX_WINDOW_RUNS or stop - offset > _MAX_WINDOW_MESSAGES:
                break
            start, first = index, offset
        if not first and not self.before:
            return whole
        self.selected = True
        if first:
            self.older_cursor = entries[first][1]["id"]
            self.older_tip = entries[first - 1][1]["id"]
        return entries[first:stop], candidates[start:end]

    def page(self, snapshot: AgUiSnapshot) -> AgUiHistoryPage:
        if not self.selected:
            return history_page(snapshot, before=self.before, turns=self.turns)
        if self.older_cursor and (
            not snapshot.messages or snapshot.messages[0].id != self.older_cursor
        ):
            raise snapshot_required()
        return AgUiHistoryPage(
            history=snapshot,
            before=self.before,
            older_cursor=self.older_cursor,
            older_tip_message_id=self.older_tip,
        )
