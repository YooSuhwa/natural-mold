"""A check that scans only the modules with a certain name misses none of them."""

import pytest

from tests import app_sources


@pytest.mark.parametrize(
    "source",
    [
        "async_ｓession()\n",
        "getattr(database, 'async_' 'session')\n",
        "getattr(database, 'async_'  # first half\n    r'session')\n",
        "getattr(database, 'async_' \\\n    'session')\n",
        "getattr(database, 'async_\\\nsession')\n",
        "getattr(database, '\\x61sync\\137session')\n",
        "getattr(database, 'async\\N{LOW LINE}session')\n",
    ],
    ids=["wide-letter", "pieces", "comment", "continued", "line-end", "codes", "character-name"],
)
def test_names_are_found_however_they_are_written(source: str) -> None:
    assert "async_session" not in source
    assert "async_session" in app_sources.searchable(source)


def test_names_added_in_the_loop_count_for_the_modules_that_follow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = {"a.py": "opened = async_session", "b.py": "rows = opened()", "c.py": "rows = 1"}
    monkeypatch.setattr(app_sources, "app_sources", lambda: sources)
    monkeypatch.setattr(app_sources, "_searchable_sources", lambda: sources)
    names = {"async_session"}
    found = []
    for module, _source in app_sources.app_sources_with(names):
        found.append(module)
        names.add("opened")
    assert found == ["a.py", "b.py"]
