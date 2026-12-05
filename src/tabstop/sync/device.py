"""This device's identity: a signing key and a key agreement key in `sync/` beside the store, laid
out as sync between devices will expect them. The folder is 0700 and each key file 0600."""

import base64
import hashlib
import json
import os
import platform
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tabstop.store import paths
from tabstop.sync import signing

NAMES = ("agreement.key", "device.json", "signing.key")


class Damaged(Exception):
    """The key folder is not one Tabstop made, so nothing is written over it."""


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    signing_seed: bytes
    signing_public: bytes
    agreement_public: bytes


def sync_dir() -> Path:
    return paths.default_db_path().parent / "sync"


def device_id(signing_public: bytes) -> str:
    """The first 16 bytes of SHA-256 over the signing public key, in lower case base32."""
    digest = hashlib.sha256(signing_public).digest()[:16]
    return base64.b32encode(digest).decode().lower().rstrip("=")


def _write(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)


def load_or_create() -> tuple[Device, bool]:
    """This device, and whether it was made now."""
    folder = sync_dir()
    paths.refuse_real_store(folder)
    present = [name for name in NAMES if (folder / name).exists()]
    if present and len(present) != len(NAMES):
        raise Damaged(f"{folder} holds some of this device's files and not all")
    if present:
        return _load(folder), False
    backend = signing.get()
    seed, public = backend.generate()
    agreement, agreement_public = backend.agreement_generate()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    name = platform.node().split(".")[0] or "this device"
    info = {
        "v": 1,
        "id": device_id(public),
        "name": name,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "signing_public": base64.b64encode(public).decode(),
        "agreement_public": base64.b64encode(agreement_public).decode(),
        "epoch": 1,
    }
    _write(folder / "signing.key", seed)
    _write(folder / "agreement.key", agreement)
    _write(folder / "device.json", (json.dumps(info, indent=2) + "\n").encode())
    return _load(folder), True


def _load(folder: Path) -> Device:
    try:
        info = json.loads((folder / "device.json").read_text())
        seed = (folder / "signing.key").read_bytes()
        public = base64.b64decode(info["signing_public"])
        agreement_public = base64.b64decode(info["agreement_public"])
        name = str(info["name"])
        found = str(info["id"])
    except (OSError, ValueError, KeyError) as error:
        raise Damaged(f"{folder} does not hold a readable device") from error
    if found != device_id(public) or len(seed) != 32:
        raise Damaged(f"{folder} holds a device whose files do not agree")
    return Device(found, name, seed, public, agreement_public)
