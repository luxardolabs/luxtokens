"""Password hashing (argon2), which the admin bootstrap signs in and sets passwords with.

Ported from luxcapital app/core/security.py (itself adapted from LuxWX core/security.py).
"""

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

_password_hasher = PasswordHasher()


# =============================================================================
# Password hashing (argon2)
# =============================================================================


def hash_password(plain_password: str) -> str:
    return _password_hasher.hash(plain_password)


def hash_needs_rehash(hashed_password: str) -> bool:
    """Whether a stored hash was made with older argon2 parameters than the hasher's now."""
    try:
        return _password_hasher.check_needs_rehash(hashed_password)
    except InvalidHashError:
        return True


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        _password_hasher.verify(hashed_password, plain_password)
        return True
    except VerifyMismatchError, InvalidHashError:
        return False
