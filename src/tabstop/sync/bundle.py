"""The bundle: a JSON body of items, signed by the exporting device, inside an age file.

The body holds the project's name and its ID on the sending device, and never a remote or a path.
Anyone who knows the passphrase can make a bundle, so what a bundle says about where it came from is
a claim (specs/sync.md 8, Phase 1 item 5)."""

import base64
import json
from datetime import datetime, timezone

from tabstop.sync import cipher, signing
from tabstop.sync.device import Device, device_id

FORMAT = "tabstop-bundle"
VERSION = 1
MAX_ITEMS = 100_000
MAX_BYTES = 64 * 1024 * 1024
# the largest encrypted file: the plaintext cap plus room for age's header and its tag on every
# 64 KiB chunk. A file over it is neither written nor read, so what export says it made can be
# opened.
MAX_FILE_BYTES = MAX_BYTES + 1024 * 1024
FIELDS = ("format", "v", "created", "device", "project", "items", "sig")

CANNOT_OPEN = "That file cannot be opened"
TOO_BIG = "This project has more than one file can hold"
HEAVY = "That file asks for more work than Tabstop will do to open it (work factor above 2^20)"
NEWER = "That file was made by a newer Tabstop"


class Refused(Exception):
    """A bundle that is not opened. The person is shown one fixed sentence, by kind."""


class TooHeavy(Refused):
    """The file asks for a work factor above the cap."""


class Invalid(Refused):
    """An item that import would refuse. It names the item (`label`), why, and the command that
    removes it (`remedy`, empty when there is none), so export can say all three."""

    def __init__(self, label: str, remedy: str = "", why: str = ""):
        super().__init__(label, why)
        self.label, self.remedy, self.why = label, remedy, why


class TooBig(Refused):
    """The items, as a file, are more than a file of this version can hold."""


class Newer(Refused):
    """The file was made by a newer Tabstop."""


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", chr(58)), ensure_ascii=True).encode()


def encode(items: list, project: dict, device: Device, passphrase: str) -> bytes:
    """The encrypted file for these items, signed with the device's key."""
    body = {
        "format": FORMAT,
        "v": VERSION,
        "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "device": {
            "id": device.id,
            "name": device.name,
            "signing_public": base64.b64encode(device.signing_public).decode(),
            "agreement_public": base64.b64encode(device.agreement_public).decode(),
        },
        "project": project,
        "items": items,
    }
    if len(items) > MAX_ITEMS:
        raise TooBig
    from tabstop.sync import importing

    importing.check_items(items)  # the exact check import runs, before a byte is written
    body["sig"] = base64.b64encode(
        signing.get().sign(device.signing_seed, canonical(body))
    ).decode()
    plain = canonical(body) + b"\n"
    if len(plain) > MAX_BYTES:
        raise TooBig
    data = cipher.get().encrypt(plain, passphrase, log_n=cipher.WRITE_LOG_N)
    if len(data) > MAX_FILE_BYTES:
        raise TooBig
    return data


def decode(data: bytes, passphrase: str) -> dict:
    """The verified body of a bundle file. Raises Refused, and writes nothing, for a wrong
    passphrase, any damaged or cut byte, a work factor above the cap or a signature that does not
    match."""
    age = cipher.get()
    if len(data) > MAX_FILE_BYTES:
        raise Refused
    try:
        plain = age.decrypt(data, passphrase, max_log_n=cipher.MAX_LOG_N)
    except age.WorkFactorTooHigh:
        raise TooHeavy from None
    except age.MissingDependency:
        raise
    except age.AgeError:
        raise Refused from None
    return parse(plain)


def parse(plain: bytes) -> dict:
    """Check a decrypted body's shape and signature."""
    if len(plain) > MAX_BYTES:
        raise Refused
    try:
        body = json.loads(plain)
        if not isinstance(body, dict) or set(body) != set(FIELDS):
            raise Refused
        if body["format"] != FORMAT or not isinstance(body["v"], int):
            raise Refused
        if body["v"] > VERSION:
            raise Newer
        device = body["device"]
        public = base64.b64decode(device["signing_public"], validate=True)
        signature = base64.b64decode(body["sig"], validate=True)
        unsigned = {name: value for name, value in body.items() if name != "sig"}
        if device["id"] != device_id(public) or not signing.get().verify(
            public, canonical(unsigned), signature
        ):
            raise Refused
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Refused from None
    if not isinstance(body["items"], list) or len(body["items"]) > MAX_ITEMS:
        raise Refused
    return body


def encode_or_invalid(items: list, project: dict, device: Device, passphrase: str):
    """`encode`, but an item import would refuse comes back as the `Invalid` value, for a caller
    that says it in its own words."""
    try:
        return encode(items, project, device, passphrase)
    except Invalid as refusal:
        return refusal
