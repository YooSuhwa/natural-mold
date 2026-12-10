from app.security import cipher
from app.security.key_provider import get_keys


def open_account_secret(ciphertext: str) -> str:
    return cipher.decrypt(ciphertext, get_keys())
