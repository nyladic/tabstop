"""The age v1 file format with one scrypt (passphrase) recipient, for Phase 1 bundles.

This follows the C2SP age specification (https://c2sp.org/age) unchanged, so the `age` tool
opens what `encrypt` writes and `decrypt` opens what `age -p` writes. Nothing is invented here.
Armor, other recipients and streaming are not supported. The whole file is held in memory.

* scrypt wraps a random 16 byte file key. The stanza is `-> scrypt <salt> <log2 N>` with r 8,
  p 1 and a 16 byte salt. It must be the only stanza.
* The header MAC (HMAC-SHA-256 under an HKDF key from the file key) is checked before any
  payload chunk is opened, and `decrypt` returns nothing unless every chunk checks out.
* The payload is a STREAM of 64 KiB ChaCha20-Poly1305 chunks under an HKDF key from the file key
  and a 16 byte nonce. The last chunk carries a flag, so truncation and reordering fail.
* `decrypt` refuses a work factor above `max_log_n` before it does any scrypt work. One scrypt
  run needs about 128 * 8 * 2**log_n bytes of memory, 256 MiB at the default write value of 18
  and 1 GiB at the default read cap of 20.

ChaCha20-Poly1305 and HKDF come from the optional `cryptography` package (the
`tabstop[sync]` extra), imported inside the functions, so importing tabstop never needs it. The
passphrase is encoded as UTF-8 and used as is, as the age tool does. A passphrase shorter than
MIN_PASSPHRASE is refused by the CLI layer and not here.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets

MIN_PASSPHRASE = 12
PASSPHRASE_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"  # 32 symbols: no l, o, 0 or 1
PASSPHRASE_BITS = 140  # 28 symbols of 5 bits, shown as seven groups of four

_VERSION_LINE = b"age-encryption.org/v1"
# Python's scrypt refuses a memory limit of 2 GiB and over, which is what 2^21 and up need, so the
# most a file is made with is 2^20, the same as the most decrypt reads by default.
MAX_ENCRYPT_LOG_N = 20

_SCRYPT_LABEL = b"age-encryption.org/v1/scrypt"
_CHUNK = 64 * 1024
_TAG = 16
_MAX_HEADER = 4096
_HINT = 'the cryptography package is missing, install it with uv tool install "tabstop[sync]"'


class AgeError(Exception):
    """Base of every error this module raises on purpose."""


class WrongPassphrase(AgeError):
    """No recipient in the file opens with this passphrase (or the file has none for one)."""


class WorkFactorTooHigh(AgeError):
    """The file asks for more scrypt work than the caller allows."""


class Malformed(AgeError):
    """The file is not a valid age passphrase file, or it was damaged or cut."""


class MissingDependency(AgeError):
    """The optional `cryptography` package, or scrypt in hashlib, is not available."""


def generate_passphrase() -> str:
    """A random passphrase of 28 symbols from a 32 symbol alphabet, 140 bits, as `abcd-efgh-...`.

    The symbols come from `secrets`. The alphabet leaves out l, o, 0 and 1 so it can be read
    aloud or copied by hand."""
    symbols = "".join(secrets.choice(PASSPHRASE_ALPHABET) for _ in range(28))
    return "-".join(symbols[i : i + 4] for i in range(0, 28, 4))


def _crypto():
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except ImportError as error:
        raise MissingDependency(_HINT) from error
    return InvalidTag, hashes, ChaCha20Poly1305, HKDF


def _hkdf(parts, key: bytes, salt: bytes | None, info: bytes) -> bytes:
    _, hashes, _, HKDF = parts
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(key)


def _scrypt(passphrase: bytes, *, salt: bytes, log_n: int) -> bytes:
    if not hasattr(hashlib, "scrypt"):
        raise MissingDependency("this Python was built without scrypt")
    n = 1 << log_n
    memory = 128 * 8 * (n + 1 + 2) + (1 << 20)
    return hashlib.scrypt(passphrase, salt=salt, n=n, r=8, p=1, maxmem=memory, dklen=32)


def _b64(data: bytes) -> bytes:
    return base64.b64encode(data).rstrip(b"=")


def _unb64(text: bytes, what: str) -> bytes:
    try:
        raw = base64.b64decode(text + b"=" * (-len(text) % 4), validate=True)
    except (binascii.Error, ValueError) as error:
        raise Malformed(f"the {what} is not base64") from error
    if _b64(raw) != text:
        raise Malformed(f"the {what} is not canonical base64")
    return raw


def _chunk_nonce(index: int, last: bool) -> bytes:
    return index.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


def _wrap_key(passphrase: str, salt: bytes, log_n: int) -> bytes:
    return _scrypt(passphrase.encode("utf-8"), salt=_SCRYPT_LABEL + salt, log_n=log_n)


def encrypt(plaintext: bytes, passphrase: str, *, log_n: int = 18) -> bytes:
    """An age v1 file holding `plaintext`, openable by `passphrase` through one scrypt stanza."""
    if not isinstance(plaintext, (bytes, bytearray, memoryview)):
        raise TypeError("plaintext must be bytes")
    if not isinstance(passphrase, str):
        raise TypeError("passphrase must be text")
    if not 1 <= log_n <= MAX_ENCRYPT_LOG_N:
        raise ValueError(
            f"log_n must be between 1 and {MAX_ENCRYPT_LOG_N}, the most Python's scrypt can run"
        )
    parts = _crypto()
    cipher = parts[2]
    plaintext = bytes(plaintext)
    file_key = os.urandom(16)
    salt = os.urandom(16)
    wrapped = cipher(_wrap_key(passphrase, salt, log_n)).encrypt(b"\x00" * 12, file_key, None)
    head = (
        _VERSION_LINE
        + b"\n-> scrypt "
        + _b64(salt)
        + b" "
        + str(log_n).encode()
        + b"\n"
        + _b64(wrapped)
        + b"\n---"
    )
    mac = hmac.digest(_hkdf(parts, file_key, b"", b"header"), head, "sha256")
    nonce = os.urandom(16)
    stream_key = cipher(_hkdf(parts, file_key, nonce, b"payload"))
    pieces = [plaintext[i : i + _CHUNK] for i in range(0, len(plaintext), _CHUNK)] or [b""]
    sealed = [
        stream_key.encrypt(_chunk_nonce(i, i == len(pieces) - 1), piece, None)
        for i, piece in enumerate(pieces)
    ]
    return head + b" " + _b64(mac) + b"\n" + nonce + b"".join(sealed)


def _next_line(data: bytes, at: int) -> tuple[bytes, int]:
    end = data.find(b"\n", at, _MAX_HEADER)
    if end < 0:
        raise Malformed("the header is cut off or too long")
    return data[at:end], end + 1


_ARGUMENT = re.compile(rb"[!-~]+")  # visible ASCII, no spaces
_BODY_LINE = re.compile(rb"[A-Za-z0-9+/]*")
_LOG_N = re.compile(rb"[1-9][0-9]{0,2}")


def _parse_header(data: bytes):
    """(stanzas, mac, header bytes the MAC covers, payload offset); each stanza is (args, body)."""
    if data.startswith(b"-----BEGIN"):
        raise Malformed("armored files are not supported")
    line, at = _next_line(data, 0)
    if line != _VERSION_LINE:
        raise Malformed("this is not an age v1 file")
    stanzas: list[tuple[list[bytes], bytes]] = []
    while True:
        start = at
        line, at = _next_line(data, at)
        if line.startswith(b"--- "):
            mac = _unb64(line[4:], "header MAC")
            if len(mac) != 32:
                raise Malformed("the header MAC has the wrong length")
            return stanzas, mac, data[: start + 3], at
        if not line.startswith(b"-> "):
            raise Malformed("the header has a line that is not a stanza")
        args = line[3:].split(b" ")
        if not all(_ARGUMENT.fullmatch(arg) for arg in args):
            raise Malformed("a stanza line is not well formed")
        body = b""
        while True:
            line, at = _next_line(data, at)
            if len(line) > 64 or not _BODY_LINE.fullmatch(line):
                raise Malformed("a stanza body line is not well formed")
            body += line
            if len(line) < 64:
                break
        stanzas.append((args, body))


def _open_payload(parts, file_key: bytes, payload: bytes) -> bytes:
    InvalidTag, _, cipher, _ = parts
    if len(payload) < 16 + _TAG:
        raise Malformed("the payload is cut off")
    nonce, body = payload[:16], payload[16:]
    stream = cipher(_hkdf(parts, file_key, nonce, b"payload"))
    full = _CHUNK + _TAG
    out = []
    index = 0
    at = 0
    while True:
        last = len(body) - at <= full
        piece = body[at : at + full]
        if last and index > 0 and len(piece) == _TAG:
            raise Malformed("the payload ends in an empty chunk")
        try:
            out.append(stream.decrypt(_chunk_nonce(index, last), piece, None))
        except InvalidTag as error:
            raise Malformed("the payload is damaged, cut or out of order") from error
        if last:
            return b"".join(out)
        at += full
        index += 1


def decrypt(data: bytes, passphrase: str, *, max_log_n: int = 20) -> bytes:
    """The plaintext of an age v1 passphrase file. Nothing is returned unless every check passes."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes")
    if not isinstance(passphrase, str):
        raise TypeError("passphrase must be text")
    parts = _crypto()
    data = bytes(data)
    stanzas, mac, covered, payload_at = _parse_header(data)
    scrypts = [s for s in stanzas if s[0][0] == b"scrypt"]
    if not scrypts:
        raise WrongPassphrase("the file has no passphrase recipient")
    if len(stanzas) != 1:
        raise Malformed("a scrypt stanza must be the only stanza in the header")
    args, body = scrypts[0]
    if len(args) != 3 or not _LOG_N.fullmatch(args[2]):
        raise Malformed("the scrypt stanza is not well formed")
    salt = _unb64(args[1], "scrypt salt")
    if len(salt) != 16:
        raise Malformed("the scrypt salt has the wrong length")
    wrapped = _unb64(body, "stanza body")
    if len(wrapped) != 32:
        raise Malformed("the wrapped file key has the wrong length")
    log_n = int(args[2])
    if log_n > max_log_n:
        raise WorkFactorTooHigh(
            f"the file asks for scrypt work 2^{log_n}, above the limit 2^{max_log_n}"
        )
    InvalidTag, _, cipher, _ = parts
    try:
        file_key = cipher(_wrap_key(passphrase, salt, log_n)).decrypt(b"\x00" * 12, wrapped, None)
    except InvalidTag as error:
        raise WrongPassphrase("the passphrase does not open this file") from error
    expected = hmac.digest(_hkdf(parts, file_key, b"", b"header"), covered, "sha256")
    if not hmac.compare_digest(expected, mac):
        raise Malformed("the header does not match its MAC")
    return _open_payload(parts, file_key, data[payload_at:])
