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
