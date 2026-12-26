"""Tell the ids LangChain gives a new message from the ones a provider or Moldy gave it.

Since langchain-core 1.9 a message built without an id gets ``lc_<uuid4>`` instead of
``None``. Code that names such a message itself asks here whether it has a name yet.
"""

from __future__ import annotations

from langchain_core.utils.utils import LC_AUTO_PREFIX, LC_ID_PREFIX


def is_auto_message_id(value: str | None) -> bool:
    return (
        value is not None
        and value.startswith(LC_AUTO_PREFIX)
        and not value.startswith(LC_ID_PREFIX)
    )


def without_auto_prefix(value: str) -> str:
    """The random UUID inside an automatic id; any other id unchanged."""
    return value.removeprefix(LC_AUTO_PREFIX) if is_auto_message_id(value) else value


def is_unnamed(value: str | None) -> bool:
    """Whether nobody named the message: it has no id, or only the automatic one."""
    return not value or is_auto_message_id(value)
