import pytest
from argon2 import extract_parameters
from argon2.low_level import Type

from app.services.password_hashing import (
    InvalidPasswordHashError,
    PasswordHashVerificationError,
    hash_password,
    password_hash_needs_rehash,
    verify_password,
)


def test_hashing_and_verification_succeed() -> None:
    encoded_hash = hash_password("candidate supplied password")

    assert encoded_hash.startswith("$argon2id$")
    assert verify_password("candidate supplied password", encoded_hash) is True
    assert password_hash_needs_rehash(encoded_hash) is False


def test_incorrect_password_is_a_mismatch() -> None:
    encoded_hash = hash_password("candidate supplied password")

    assert verify_password("incorrect password", encoded_hash) is False


def test_hashing_uses_a_different_salt_for_each_hash() -> None:
    first_hash = hash_password("same password")
    second_hash = hash_password("same password")

    assert first_hash != second_hash
    assert first_hash.split("$")[4] != second_hash.split("$")[4]
    assert extract_parameters(first_hash).salt_len == 16
    assert extract_parameters(second_hash).salt_len == 16


def test_encoded_hash_contains_the_approved_argon2id_parameters() -> None:
    parameters = extract_parameters(hash_password("candidate supplied password"))

    assert parameters.type is Type.ID
    assert parameters.version == 19
    assert parameters.memory_cost == 19_456
    assert parameters.time_cost == 2
    assert parameters.parallelism == 1
    assert parameters.salt_len == 16
    assert parameters.hash_len == 32


def test_outdated_parameters_require_rehash() -> None:
    from argon2 import Parameters, PasswordHasher

    outdated_hasher = PasswordHasher.from_parameters(
        Parameters(
            type=Type.ID,
            version=19,
            salt_len=16,
            hash_len=32,
            time_cost=1,
            memory_cost=19_456,
            parallelism=1,
        )
    )
    outdated_hash = outdated_hasher.hash("candidate supplied password")

    assert password_hash_needs_rehash(outdated_hash) is True


@pytest.mark.parametrize(
    ("encoded_hash", "expected_verification_error"),
    [
        ("", InvalidPasswordHashError),
        ("not-a-phc-hash", InvalidPasswordHashError),
        ("$argon2id$v=19$", PasswordHashVerificationError),
    ],
)
def test_invalid_stored_hashes_raise_a_distinct_error(
    encoded_hash: str,
    expected_verification_error: type[Exception],
) -> None:
    with pytest.raises(expected_verification_error):
        verify_password("candidate supplied password", encoded_hash)

    with pytest.raises(InvalidPasswordHashError):
        password_hash_needs_rehash(encoded_hash)
