"""Password hashing (Argon2id, compatible with PHP's password_hash(PASSWORD_ARGON2ID))."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        return False
    if password_hash.startswith("$argon2"):
        try:
            return _hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False
    if password_hash.startswith(("$2y$", "$2a$", "$2b$")):
        try:  # Hashes created by older (bcrypt based) versions
            import bcrypt

            return bcrypt.checkpw(password.encode(), password_hash.replace("$2y$", "$2b$", 1).encode())
        except ImportError:
            return False
    return False


def needs_rehash(password_hash: str) -> bool:
    if not password_hash.startswith("$argon2"):
        return True
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True
