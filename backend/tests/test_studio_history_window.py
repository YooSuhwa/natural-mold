from types import SimpleNamespace

from app.services.ag_ui_history_pages import HistoryWindow


def test_resume_chain_stays_with_its_user_request():
    candidates = []
    owners = {}
    entries = []
    for i in range(6):
        root = len(candidates)
        for j in range(5):
            k = len(candidates)
            candidates.append(
                SimpleNamespace(
                    id=k,
                    source="chat" if not j else "resume",
                    parent_run_id=k - 1 if j else None,
                    status="interrupted" if j < 4 else "completed",
                    is_active=False,
                    run_source="CHAT",
                )
            )
        owners.update({f"u{i}": root, f"a{i}": len(candidates) - 1})
        entries.extend(
            [(None, {"role": "user", "id": f"u{i}"}), (None, {"role": "assistant", "id": f"a{i}"})]
        )
    runs = SimpleNamespace(
        candidates=candidates,
        message_runs=owners,
        branch_verified=set(owners.values()) | set(range(30)),
        independent=False,
    )
    window = HistoryWindow(None, 10)
    messages, selected = window.select(entries, runs)
    assert selected == candidates[-5:]
    assert messages == entries[-2:]
    assert window.older_cursor == "u5"
    assert window.older_tip == "a4"
    older = HistoryWindow(window.older_cursor, 10)
    assert older.select(entries, runs)[1] == candidates[-10:-5]
    candidates[29].is_active = True
    candidates[29].status = "running"
    assert HistoryWindow(None, 10).select(entries, runs)[1] == candidates[-5:]
    candidates[27].is_active = True
    assert HistoryWindow(None, 10).select(entries, runs) == (entries, candidates)
    candidates[27].is_active = False
    candidates[29].parent_run_id = 1
    assert HistoryWindow(None, 10).select(entries, runs) == (entries, candidates)


def test_medium_document_chat_keeps_complete_turns_without_loading_all_drafts():
    candidates = []
    entries = []
    owners = {}
    for n, length in enumerate((1, 3, 1, 1, 2, 2, 2, 7, 1, 1, 1)):
        for i in range(length):
            number = len(candidates)
            candidates.append(
                SimpleNamespace(
                    id=number,
                    source="resume" if i else "chat",
                    parent_run_id=number - 1 if i else None,
                    status="completed" if i == length - 1 else "interrupted",
                    is_active=False,
                    run_source="CHAT",
                )
            )
            if not i:
                owners[f"u{n}"] = number
                entries.append((None, {"id": f"u{n}", "role": "user"}))
            owners[f"a{n}-{i}"] = number
            entries.append((None, {"id": f"a{n}-{i}", "role": "assistant"}))
    runs = SimpleNamespace(
        candidates=candidates,
        branch_verified=set(owners.values()),
        message_runs=owners,
        independent=False,
    )
    page = HistoryWindow(None, 10)
    latest, selected = page.select(entries, runs)
    assert [r.id for r in selected] == [19, 20, 21]
    assert latest == entries[-6:] and page.older_cursor == "u8"
    older = HistoryWindow(page.older_cursor, 10)
    previous, batch = older.select(entries, runs)
    assert batch == candidates[12:19] and previous == entries[-14:-6]
    whole = list(latest)
    while page.older_cursor:
        page = HistoryWindow(page.older_cursor, 10)
        before, _ = page.select(entries, runs)
        assert before and page.selected
        whole = before + whole
    assert whole == entries
    runs.branch_verified.remove(1)
    assert HistoryWindow(None, 10).select(entries, runs) == (entries, candidates)


def test_a_long_document_build_does_not_block_recent_edits_or_split_a_resume():
    candidates = []
    entries = []
    owners = {}
    turns = []
    for n, length in enumerate([1, 1, 1, 1, 3, 1, 1]):
        begin = len(entries)
        for i in range(length):
            run = len(candidates)
            candidates.append(
                SimpleNamespace(
                    id=run,
                    source="resume" if i else "chat",
                    parent_run_id=run - 1 if i else None,
                    status="completed" if i == length - 1 else "interrupted",
                    is_active=False,
                    run_source="CHAT",
                )
            )
            roles = [] if i else ["user"]
            roles += ["assistant", "tool"] * (31 if n == 4 and not i else 1)
            for role in [*roles, "assistant"]:
                mid = f"m{len(entries)}"
                owners[mid] = run
                entries.append((None, {"id": mid, "role": role}))
        turns.append(entries[begin:])
    runs = SimpleNamespace(
        candidates=candidates,
        branch_verified=set(owners.values()),
        message_runs=owners,
        independent=False,
    )
    latest = HistoryWindow(None, 10)
    edits, selected = latest.select(entries, runs)
    assert edits == turns[5] + turns[6]
    assert selected == candidates[7:]
    assert latest.older_tip == turns[4][-1][1]["id"]
    assert latest.older_cursor == turns[5][0][1]["id"]
    middle = HistoryWindow(latest.older_cursor, 10)
    build, chain = middle.select(entries, runs)
    assert build == turns[4] and chain == candidates[4:7]
    older = HistoryWindow(middle.older_cursor, 10)
    earlier, _ = older.select(entries, runs)
    assert older.selected and older.older_cursor is None and earlier + build + edits == entries
    existing = HistoryWindow(turns[1][0][1]["id"], 10)
    assert existing.select(entries, runs) == (turns[0], candidates[:1])
    candidates[5].parent_run_id = 2
    assert HistoryWindow(None, 10).select(entries, runs) == (entries, candidates)
