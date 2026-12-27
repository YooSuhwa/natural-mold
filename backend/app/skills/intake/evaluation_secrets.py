from collections.abc import Iterable

from app.execution_digest import canonical_bytes


def contains_credential(payload: bytes, secrets: Iterable[str] | None) -> bool:
    for value in secrets or ():
        if not value:
            continue
        encoded = canonical_bytes(value)[1:-1]
        if encoded in payload:
            return True
        if b"\\" in encoded and canonical_bytes(encoded.decode())[1:-1] in payload:
            return True
    return False
