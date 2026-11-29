from argon2 import Parameters, PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.low_level import Type

_ARGON2ID_PARAMETERS = Parameters(
    type=Type.ID,
    version=19,
    salt_len=16,
    hash_len=32,
    time_cost=2,
    memory_cost=19_456,
    parallelism=1,
)
_PASSWORD_HASHER = PasswordHasher.from_parameters(_ARGON2ID_PARAMETERS)


class InvalidPasswordHashError(ValueError):
    """A stored password hash is malformed or cannot be parsed."""


class PasswordHashVerificationError(RuntimeError):
    """Argon2 could not verify a parsed hash for a reason other than mismatch."""


def hash_password(password: str) -> str:
    """Return the approved Argon2id PHC encoding for a plaintext password."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, encoded_hash: str) -> bool:
    """Verify a password, returning False only for an ordinary mismatch."""
    try:
        _PASSWORD_HASHER.verify(encoded_hash, password)
    except VerifyMismatchError:
        return False
    except InvalidHashError:
        raise InvalidPasswordHashError("Stored password hash is invalid.") from None
    except VerificationError:
        raise PasswordHashVerificationError(
            "Stored password hash could not be verified."
        ) from None
    return True


def password_hash_needs_rehash(encoded_hash: str) -> bool:
    """Return whether the stored hash uses parameters older than the approved set."""
    try:
        return _PASSWORD_HASHER.check_needs_rehash(encoded_hash)
    except InvalidHashError:
        raise InvalidPasswordHashError("Stored password hash is invalid.") from None
