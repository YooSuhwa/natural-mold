"""Password hashing, including verification of historic bcrypt hashes."""

from __future__ import annotations

import bcrypt as _bcrypt

if not hasattr(_bcrypt, "__about__"):

    class _About:
        __version__ = getattr(_bcrypt, "__version__", "4.0.0")

    _bcrypt.__about__ = _About()  # type: ignore[attr-defined]

from passlib.context import CryptContext

_pwd_context = CryptContext(
    schemes=["bcrypt_sha256", "bcrypt"],
    bcrypt_sha256__rounds=12,
    deprecated="auto",
    bcrypt__rounds=12,
)


def hash_password(plain: str) -> str:
    """Hash the entire password with a fresh salt."""

    return _pwd_context.hash(plain)


def verify_password(plain: str, hashed: str | None) -> bool:
    """Return ``True`` iff ``plain`` matches ``hashed``.

    A ``None`` hash (OAuth-only user, password not set) yields ``False``
    without raising — callers want a uniform "wrong credentials" response,
    not a 500.
    """

    if not hashed:
        return False
    try:
        return _pwd_context.verify(plain, hashed)
    except ValueError:
        return False
