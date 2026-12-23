"""The modules below ``backend/app`` for the checks that scan all of them.

Each module is read once per process and only its text is kept. A check parses just the
modules that contain a name it looks for, because the others cannot break its rule.
"""

from __future__ import annotations

import ast
import re
import unicodedata
from collections.abc import Collection, Iterator
from functools import cache
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
SPLIT_OR_ESCAPED_NAME = re.compile(r"""\\[\n0-7NUux]|["']\w+["'](?:\s|#.*\n)*[a-zA-Z]{0,2}["']""")


def app_modules() -> set[str]:
    """Name every module by its file: ``pkgutil`` skips folders without ``__init__.py``.

    The scripts of the built-in skills are data and not modules of the product.
    """
    return {
        ".".join(path.relative_to(APP.parent).with_suffix("").parts).removesuffix(".__init__")
        for path in APP.rglob("*.py")
        if "system_skill_packages" not in path.parts
    }


@cache
def app_sources() -> dict[str, str]:
    """Return the text of every module by its path below ``app``."""
    return {
        path.relative_to(APP).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(APP.rglob("*.py"))
    }


def searchable(source: str) -> str:
    """Return a text in which every name of the module stands the way Python reads it.

    Python reads a full-width ``ｒun`` as ``run`` and joins ``"create_" "run"`` to one string.
    """
    text = unicodedata.normalize("NFKC", source)
    if SPLIT_OR_ESCAPED_NAME.search(source):
        constants = (n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant))
        text = "\n".join([text, *(value for value in constants if isinstance(value, str))])
    return text


@cache
def _searchable_sources() -> dict[str, str]:
    return {module: searchable(source) for module, source in app_sources().items()}


def app_sources_with(names: Collection[str | re.Pattern[str]]) -> Iterator[tuple[str, str]]:
    """Yield the path and text of every module that contains one of the names or patterns.

    A module left out has none of the names, neither in its code nor as a whole string.
    A loop may add names: they count for the modules that follow.
    """
    for module, text in _searchable_sources().items():
        if any(name in text if isinstance(name, str) else name.search(text) for name in names):
            yield module, app_sources()[module]
