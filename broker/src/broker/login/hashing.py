import hashlib
import secrets
from typing import Final

# OWASP's scrypt setting that needs 32 MB for each check. Hashes name the setting they were made
# with, so that after a change here the old ones are refused at startup, not at every login.
_COST: Final = 2**15
_BLOCK_SIZE: Final = 8
_PARALLELISM: Final = 3
_SCHEME: Final = f"scrypt-{_COST}-{_BLOCK_SIZE}-{_PARALLELISM}"
_SALT_BYTES: Final = 16
_KEY_BYTES: Final = 32

MAX_PASSWORD_LENGTH: Final = 256
PASSWORD_HASH_PATTERN: Final = (
    rf"^{_SCHEME}:[0-9a-f]{{{2 * _SALT_BYTES}}}:[0-9a-f]{{{2 * _KEY_BYTES}}}$"
)
TOKEN_HASH_PATTERN: Final = r"^[0-9a-f]{64}$"  # noqa: S105 - a pattern, not a credential


def _format(salt: bytes, key: bytes) -> str:
    return f"{_SCHEME}:{salt.hex()}:{key.hex()}"


def _scrypt(password: str, salt: bytes) -> str:
    key = hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=_COST,
        r=_BLOCK_SIZE,
        p=_PARALLELISM,
        dklen=_KEY_BYTES,
        maxmem=256 * _COST * _BLOCK_SIZE,
    )
    return _format(salt, key)


def hash_password(password: str) -> str:
    return _scrypt(password, secrets.token_bytes(_SALT_BYTES))


def password_matches(password: str, password_hash: str) -> bool:
    """Slow on purpose, so never call it on the event loop."""
    _, salt, _ = password_hash.split(":")
    return secrets.compare_digest(_scrypt(password, bytes.fromhex(salt)), password_hash)


def random_password_hash() -> str:
    """Return a hash that no password is known for, and that takes as long to check as any other."""
    return _format(secrets.token_bytes(_SALT_BYTES), secrets.token_bytes(_KEY_BYTES))


def hash_token(token: str) -> str:
    """One fast round is enough here: tokens are long and random, so they cannot be guessed."""
    return hashlib.sha256(token.encode()).hexdigest()
