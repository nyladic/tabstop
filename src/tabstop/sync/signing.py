"""Ed25519 signatures and X25519 keys, from the optional `cryptography` package. It is imported when
a key is made or checked and never before, so a hook and every other command stay free of it."""

MESSAGE = "This needs the cryptography package. Run uv tool install 'tabstop[sync]'"

_held: dict = {}


class Missing(Exception):
    """`cryptography` is not installed."""


def use(backend: object | None) -> None:
    """Use `backend` (the same API as Real) instead of cryptography, or the real one when None."""
    _held["backend"] = backend


class Real:
    """The API: generate, agreement_generate, sign and verify, on raw 32 byte keys."""

    @staticmethod
    def _load():
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import ed25519, x25519
        except ImportError as error:
            raise Missing(MESSAGE) from error
        return InvalidSignature, serialization, ed25519, x25519

    @classmethod
    def _raw(cls, key) -> bytes:
        _, serialization, _, _ = cls._load()
        return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    @classmethod
    def generate(cls) -> tuple[bytes, bytes]:
        """A new signing key as (private seed, public key)."""
        _, serialization, ed25519, _ = cls._load()
        key = ed25519.Ed25519PrivateKey.generate()
        seed = key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        return seed, cls._raw(key.public_key())

    @classmethod
    def agreement_generate(cls) -> tuple[bytes, bytes]:
        """A new key agreement key as (private, public)."""
        _, serialization, _, x25519 = cls._load()
        key = x25519.X25519PrivateKey.generate()
        private = key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        return private, cls._raw(key.public_key())

    @classmethod
    def sign(cls, seed: bytes, message: bytes) -> bytes:
        _, _, ed25519, _ = cls._load()
        return ed25519.Ed25519PrivateKey.from_private_bytes(seed).sign(message)

    @classmethod
    def verify(cls, public: bytes, message: bytes, signature: bytes) -> bool:
        invalid, _, ed25519, _ = cls._load()
        try:
            ed25519.Ed25519PublicKey.from_public_bytes(public).verify(signature, message)
        except (invalid, ValueError):
            return False
        return True


def get():
    return _held.get("backend") or Real
