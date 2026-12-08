"""The device key folder is whole or absent, a folder an older version left half made is rebuilt,
and no machine name is carried in a bundle."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import json
import os
import platform
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from synckit import have_cryptography
from tabstop.sync import device


class Atomic(unittest.TestCase):
    def setUp(self):
        if not have_cryptography():
            self.skipTest("the cryptography package is not installed")
        self.root = Path(tempfile.mkdtemp(prefix="dk"))
        self.folder = self.root / "sync"
        patch = mock.patch.object(device, "sync_dir", return_value=self.folder)
        patch.start()
        self.addCleanup(patch.stop)
        refuse = mock.patch.object(device.paths, "refuse_real_store")
        refuse.start()
        self.addCleanup(refuse.stop)

    def test_a_cut_off_creation_leaves_no_folder_and_the_next_call_makes_one(self):
        real = device._write
        calls = []

        def cut(path, data):
            calls.append(path.name)
            if len(calls) == 3:
                raise KeyboardInterrupt
            real(path, data)

        with mock.patch.object(device, "_write", cut), self.assertRaises(KeyboardInterrupt):
            device.load_or_create()
        self.assertFalse(self.folder.exists())
        self.assertEqual(os.listdir(self.root), [])  # the temporary folder is gone too
        made, fresh = device.load_or_create()
        self.assertTrue(fresh)
        self.assertEqual(sorted(os.listdir(self.folder)), sorted(device.NAMES))
        self.assertEqual(device.load_or_create()[0].id, made.id)

    def test_a_half_made_folder_of_keys_alone_is_rebuilt(self):
        self.folder.mkdir()
        (self.folder / "signing.key").write_bytes(b"x" * 32)
        (self.folder / "agreement.key").write_bytes(b"y" * 32)
        made, fresh = device.load_or_create()
        self.assertTrue(fresh)
        self.assertEqual(len(made.signing_seed), 32)

    def test_a_folder_with_an_identity_and_a_lost_key_is_still_damaged(self):
        device.load_or_create()
        (self.folder / "signing.key").unlink()
        with self.assertRaises(device.Damaged):
            device.load_or_create()

    def test_the_machine_name_is_not_stored_or_carried(self):
        with mock.patch.object(platform, "node", return_value="my-laptop.local"):
            made, _ = device.load_or_create()
        self.assertNotIn("my-laptop", (self.folder / "device.json").read_text())
        info = json.loads((self.folder / "device.json").read_text())
        info["name"] = "old-host-name"  # a file an older version wrote
        (self.folder / "device.json").write_text(json.dumps(info))
        self.assertEqual(device.load_or_create()[0].name, device.DEVICE_NAME)
        self.assertEqual(made.name, device.DEVICE_NAME)


if __name__ == "__main__":
    unittest.main()
