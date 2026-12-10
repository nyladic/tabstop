"""Stand-ins for the two crypto modules, with the same API as the real ones, so the sync tests
are green with no `cryptography` installed and before the age module has merged.

`Age` has the API of tabstop.sync.age (feat/sync-age). `Signer` has the API of
tabstop.sync.signing. Neither is secure, and neither is ever used outside the tests."""

import hashlib
import hmac
import os

MIN_PASSPHRASE = 12


class AgeError(Exception):
    pass


class WrongPassphrase(AgeError):
    pass


class WorkFactorTooHigh(AgeError):
    pass


class Malformed(AgeError):
    pass


class MissingDependency(AgeError):
    pass


class Age:
    """A reversible container with a header, a work factor and a MAC. It counts the key
    derivations it does, so a test can show a refusal ran none."""

    MIN_PASSPHRASE = MIN_PASSPHRASE
    AgeError = AgeError
    WrongPassphrase = WrongPassphrase
    WorkFactorTooHigh = WorkFactorTooHigh
    Malformed = Malformed
    MissingDependency = MissingDependency
    MAGIC = b"fake-age-v1\n"

    def __init__(self):
        self.derivations = 0

    def _key(self, passphrase: str, salt: bytes) -> bytes:
        self.derivations += 1
        return hashlib.pbkdf2_hmac(
            "sha256", passphrase.encode(), salt, 1
        )  # a fake: one round keeps tests fast

    def _stream(self, key: bytes, size: int) -> bytes:
        out = b""
        counter = 0
        while len(out) < size:
            out += hashlib.sha256(key + counter.to_bytes(8, "big")).digest()
            counter += 1
        return out[:size]

    def encrypt(self, plaintext: bytes, passphrase: str, *, log_n: int = 18) -> bytes:
        salt = os.urandom(16)
        key = self._key(passphrase, salt)
        body = bytes(a ^ b for a, b in zip(plaintext, self._stream(key, len(plaintext))))
        head = self.MAGIC + b"%02d\n" % log_n + salt
        return head + body + hmac.new(key, head + body, "sha256").digest()

    def decrypt(self, data: bytes, passphrase: str, *, max_log_n: int = 20) -> bytes:
        size = len(self.MAGIC) + 3 + 16
        if not data.startswith(self.MAGIC) or len(data) < size + 32:
            raise Malformed("not a bundle")
        try:
            log_n = int(data[len(self.MAGIC) : len(self.MAGIC) + 2])
        except ValueError:
            raise Malformed("bad header") from None
        if log_n > max_log_n:
            raise WorkFactorTooHigh("work factor")
        head, body, mac = data[:size], data[size:-32], data[-32:]
        key = self._key(passphrase, head[-16:])
        if not hmac.compare_digest(hmac.new(key, head + body, "sha256").digest(), mac):
            raise WrongPassphrase("wrong passphrase or damaged file")
        return bytes(a ^ b for a, b in zip(body, self._stream(key, len(body))))

    def generate_passphrase(self) -> str:
        return "-".join(os.urandom(2).hex() for _ in range(6))


class Signer:
    """The signing API: key pairs, sign and verify. A signature is a hash of the public key and
    the message, which is forgeable and enough to see a changed byte."""

    class Missing(Exception):
        pass

    @staticmethod
    def generate() -> tuple[bytes, bytes]:
        seed = os.urandom(32)
        return seed, hashlib.sha256(b"pub" + seed).digest()

    @staticmethod
    def agreement_generate() -> tuple[bytes, bytes]:
        seed = os.urandom(32)
        return seed, hashlib.sha256(b"agree" + seed).digest()

    @staticmethod
    def sign(seed: bytes, message: bytes) -> bytes:
        public = hashlib.sha256(b"pub" + seed).digest()
        return hashlib.sha256(public + message).digest() * 2

    @staticmethod
    def verify(public: bytes, message: bytes, signature: bytes) -> bool:
        return hmac.compare_digest(hashlib.sha256(public + message).digest() * 2, signature)
