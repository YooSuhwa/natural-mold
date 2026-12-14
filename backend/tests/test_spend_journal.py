"""Durable measurement before a terminal transaction or a disconnected database."""

from decimal import Decimal
from pathlib import Path

import pytest

from app.services import spend_writer
from app.services.spend_writer import SpendEntry, collect_run_spend
from tests.test_spend_recovery import charge, totals, writer


def _before_rename(path: Path) -> None:
    path.rename(path.with_suffix(".writing"))


def _files(root: Path) -> list[Path]:
    return list(root.iterdir())


async def test_disconnected_database_keeps_encrypted_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    q = writer()
    q.journal_dir = tmp_path
    entry = charge()

    async def offline(*args: object) -> None:
        raise ConnectionError("database unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(spend_writer, "stage", offline)
        with pytest.raises(ConnectionError):
            await q.add(entry)
        await q.recover()
        assert await totals() == {}
    [receipt] = _files(tmp_path)
    raw = receipt.read_bytes()
    assert str(entry.tenant_id).encode() not in raw and b"0.25" not in raw
    assert receipt.stat().st_mode & 0o077 == 0
    restarted = writer()
    restarted.journal_dir = tmp_path
    await restarted.recover()
    assert not receipt.exists()
    receipt.write_bytes(raw)
    await restarted.recover()
    assert not receipt.exists()
    assert await totals() == {entry.user_id: (1, 3, 2, Decimal("0.25"))}


@pytest.mark.parametrize("committed", [True, False])
async def test_collector_owns_pending_measurement_until_exit(
    tmp_path: Path, committed: bool
) -> None:
    owner, other = writer(), writer()
    owner.journal_dir = other.journal_dir = tmp_path
    entry = charge()
    entries: list[SpendEntry] = []
    with collect_run_spend(entry.tenant_id, entries):
        await owner.add(entry)
        await other.recover()
        assert await totals() == {}
        assert entries == [entry]
        if committed:
            await owner._flush_batch(entries)
    await other.recover()
    await other.recover()
    assert await totals() == {entry.user_id: (1, 3, 2, Decimal("0.25"))}
    assert not _files(tmp_path)


async def test_recover_synced_record_before_rename(tmp_path: Path) -> None:
    q, entry = writer(), charge()
    q.journal_dir = tmp_path
    with collect_run_spend(entry.tenant_id, []):
        await q.add(entry)
    [path] = _files(tmp_path)
    _before_rename(path)
    await q.recover()
    assert await totals() == {entry.user_id: (1, 3, 2, Decimal("0.25"))}
    assert not _files(tmp_path)


async def test_tampered_record_and_foreign_database_cannot_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets

    from app.config import settings
    from app.security import cipher, key_provider

    q, first, second = writer(), charge(), charge()
    q.journal_dir = tmp_path
    with collect_run_spend(first.tenant_id, []):
        await q.add(first)
    [path] = _files(tmp_path)
    raw = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(settings, "database_url", "postgresql+asyncpg://localhost/elsewhere")
        await q.recover()
        assert await totals() == {}
        assert path.read_bytes() == raw
    path.write_bytes(raw[:-8] + b"!!!!!!!!")
    with collect_run_spend(second.tenant_id, []):
        await q.add(second)
    keys = [cipher.CipherKey.from_hex(secrets.token_hex(32)), *key_provider.get_keys()]
    monkeypatch.setattr(key_provider, "get_keys", lambda: keys)
    await q.recover()
    assert await totals() == {second.user_id: (1, 3, 2, Decimal("0.25"))}
    assert _files(tmp_path) == [path]
    path.write_bytes(raw)
    await q.recover()
    assert await totals() == {
        entry.user_id: (1, 3, 2, Decimal("0.25")) for entry in (first, second)
    }
    assert not _files(tmp_path)


async def test_disconnected_first_company_does_not_block_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import spend_journal

    q, first, second = writer(), charge(), charge()
    q.journal_dir = tmp_path
    with collect_run_spend(first.tenant_id, []):
        await q.add(first)
    [oldest] = _files(tmp_path)
    with collect_run_spend(second.tenant_id, []):
        await q.add(second)
    [later] = [p for p in _files(tmp_path) if p != oldest]
    original = q._stage

    async def disconnected(entry: SpendEntry) -> None:
        if entry.tenant_id == first.tenant_id:
            raise ConnectionError("one company unavailable")
        await original(entry)

    with monkeypatch.context() as patch:
        patch.setattr(spend_journal, "_paths", lambda root: [oldest, later])
        patch.setattr(q, "_stage", disconnected)
        await q.recover()
        assert await totals() == {second.user_id: (1, 3, 2, Decimal("0.25"))}
        assert _files(tmp_path) == [oldest]
    await q.recover()
    assert await totals() == {
        entry.user_id: (1, 3, 2, Decimal("0.25")) for entry in (first, second)
    }
    assert not _files(tmp_path)


async def test_unwritable_journal_preserves_database_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from app.services import spend_journal

    q, entry = writer(), charge()
    q.journal_dir = tmp_path

    def full(*args: object) -> None:
        raise OSError("secret contents")

    monkeypatch.setattr(spend_journal, "save", full)
    await q.add(entry)
    await q.stop()
    assert await totals() == {entry.user_id: (1, 3, 2, Decimal("0.25"))}
    assert "spend journal unavailable" in caplog.text
    assert "secret contents" not in caplog.text
