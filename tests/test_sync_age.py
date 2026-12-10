"""The age v1 passphrase format of an encrypted bundle. The scrypt vectors come from the C2SP CCTV
project, read as data. Cases that need the `cryptography` package skip with a reason when it is
missing, and fail instead when TABSTOP_REQUIRE_CRYPTO=1 (the CI job that installs the extra sets
it)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(HERE.parent / "src"))

from tabstop.sync import age

VECTORS = HERE / "data" / "age_cctv"
HAVE = importlib.util.find_spec("cryptography") is not None
REQUIRED = os.environ.get("TABSTOP_REQUIRE_CRYPTO") == "1"
needs_crypto = unittest.skipUnless(HAVE, "the cryptography package is not installed")
PASS = "correct horse battery"
FAST = 4  # log2 of the scrypt work factor used where speed matters
CHUNK = 64 * 1024


class RequiredCrypto(unittest.TestCase):
    def test_crypto_is_present_where_ci_requires_it(self):
        if REQUIRED:
            self.assertTrue(HAVE, "TABSTOP_REQUIRE_CRYPTO=1 but cryptography is not installed")


class NoDependency(unittest.TestCase):
    """The module and the package import with no cryptography, and say so when it is used."""

    def run_child(self, code):
        script = (
            "import sys\n"
            "sys.modules['cryptography'] = None\n"
            f"sys.path.insert(0, {str(HERE.parent / 'src')!r})\n" + code
        )
        return subprocess.run(
            [sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=60
        )

    def test_import_never_needs_the_package(self):
        done = self.run_child(
            "import tabstop, tabstop.sync.age as a\n"
            "assert a.MIN_PASSPHRASE == 12\n"
            "print(len(a.generate_passphrase()))"
        )
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_use_raises_missing_dependency_with_a_one_line_hint(self):
        done = self.run_child(
            "import tabstop.sync.age as a\n"
            "for call in (lambda: a.encrypt(b'x', 'p'), lambda: a.decrypt(b'x', 'p')):\n"
            "    try:\n        call()\n"
            "    except a.MissingDependency as error:\n"
            "        print(error)\n"
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.strip().splitlines()
        self.assertEqual(len(lines), 2, done.stdout)
        for line in lines:
            self.assertIn("tabstop[sync]", line)

    def test_importing_the_module_does_not_load_the_package(self):
        done = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                f"import sys; sys.path.insert(0, {str(HERE.parent / 'src')!r});"
                "import tabstop.sync.age; print('cryptography' in sys.modules)",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.stdout.strip(), "False", done.stderr)

    def test_exception_family(self):
        for kind in (
            age.WrongPassphrase,
            age.WorkFactorTooHigh,
            age.Malformed,
            age.MissingDependency,
        ):
            self.assertTrue(issubclass(kind, age.AgeError))
        self.assertTrue(issubclass(age.AgeError, Exception))


class GeneratedPassphrase(unittest.TestCase):
    def test_strength_and_shape(self):
        seen = {age.generate_passphrase() for _ in range(500)}
        self.assertEqual(len(seen), 500)
        for word in seen:
            self.assertGreaterEqual(len(word), age.MIN_PASSPHRASE)
            self.assertRegex(word, r"^[a-z2-9]{4}(-[a-z2-9]{4}){6}$")
        symbols = {c for word in seen for c in word if c != "-"}
        self.assertEqual(len(age.PASSPHRASE_ALPHABET), 32)
        self.assertLessEqual(symbols, set(age.PASSPHRASE_ALPHABET))
        self.assertGreaterEqual(age.PASSPHRASE_BITS, 128)

    def test_constant(self):
        self.assertEqual(age.MIN_PASSPHRASE, 12)


def read_vector(name):
    raw = (VECTORS / name).read_bytes()
    head, _, body = raw.partition(b"\n\n")
    keys = {}
    for line in head.decode().splitlines():
        key, _, value = line.partition(": ")
        keys.setdefault(key, []).append(value)
    return keys, body


@needs_crypto
class Vectors(unittest.TestCase):
    """The CCTV passphrase vectors, one subtest each."""

    def test_every_vector_gets_its_verdict(self):
        names = sorted(p.name for p in VECTORS.glob("scrypt*"))
        self.assertGreaterEqual(len(names), 23)
        for name in names:
            with self.subTest(vector=name):
                keys, body = read_vector(name)
                passphrase = keys["passphrase"][0]
                expect = keys["expect"][0]
                if expect == "success":
                    plain = age.decrypt(body, passphrase)
                    self.assertEqual(hashlib.sha256(plain).hexdigest(), keys["payload"][0])
                elif expect == "no match":
                    with self.assertRaises(age.WrongPassphrase):
                        age.decrypt(body, passphrase)
                elif expect == "header failure" and name == "scrypt_work_factor_23":
                    with self.assertRaises(age.WorkFactorTooHigh):
                        age.decrypt(body, passphrase)
                elif expect == "header failure":
                    with self.assertRaises(age.Malformed):
                        age.decrypt(body, passphrase)
                else:
                    self.fail(f"unhandled expectation {expect!r}")

    def test_work_factor_23_is_refused_before_any_scrypt_work(self):
        _, body = read_vector("scrypt_work_factor_23")
        with (
            mock.patch.object(age, "_scrypt", side_effect=AssertionError("scrypt ran")),
            self.assertRaises(age.WorkFactorTooHigh),
        ):
            age.decrypt(body, "password")


@needs_crypto
class RoundTrip(unittest.TestCase):
    def test_sizes_around_the_chunk_boundary(self):
        for size in (0, 1, 15, 16, CHUNK - 1, CHUNK, CHUNK + 1, 2 * CHUNK, 2 * CHUNK + 5, 300000):
            with self.subTest(size=size):
                plain = bytes((i * 7) % 251 for i in range(size))
                self.assertEqual(age.decrypt(age.encrypt(plain, PASS, log_n=FAST), PASS), plain)

    def test_empty_plaintext_is_one_empty_final_chunk(self):
        blob = age.encrypt(b"", PASS, log_n=FAST)
        payload = blob[blob.index(b"\n--- ") + 1 :]
        payload = payload[payload.index(b"\n") + 1 :]
        self.assertEqual(len(payload), 16 + 16)  # nonce, then the tag of one empty chunk

    def test_chunk_layout(self):
        # a plaintext of exactly one chunk has one final chunk, not an extra empty one
        blob = age.encrypt(b"x" * CHUNK, PASS, log_n=FAST)
        self.assertEqual(len(blob) - header_length(blob), 16 + CHUNK + 16)
        blob = age.encrypt(b"x" * (CHUNK + 1), PASS, log_n=FAST)
        self.assertEqual(len(blob) - header_length(blob), 16 + CHUNK + 16 + 1 + 16)

    def test_header_is_one_scrypt_stanza_in_age_form(self):
        blob = age.encrypt(b"hello", PASS, log_n=FAST)
        lines = blob[: header_length(blob)].split(b"\n")
        self.assertEqual(lines[0], b"age-encryption.org/v1")
        self.assertRegex(lines[1].decode(), r"^-> scrypt [A-Za-z0-9+/]{22} 4$")
        self.assertRegex(lines[2].decode(), r"^[A-Za-z0-9+/]{43}$")
        self.assertRegex(lines[3].decode(), r"^--- [A-Za-z0-9+/]{43}$")
        self.assertEqual(lines[4], b"")
        self.assertEqual(len(lines), 5)

    def test_default_work_factor_is_18(self):
        with (
            mock.patch.object(age, "_scrypt", side_effect=RuntimeError("stop")) as scrypt,
            self.assertRaises(RuntimeError),
        ):
            age.encrypt(b"x", PASS)
        self.assertEqual(scrypt.call_args.kwargs["log_n"], 18)

    def test_nothing_repeats(self):
        blobs = [age.encrypt(b"same", PASS, log_n=1) for _ in range(300)]
        salts = {b.split(b"\n")[1].split(b" ")[2] for b in blobs}
        nonces = {b[header_length(b) : header_length(b) + 16] for b in blobs}
        self.assertEqual(len(salts), 300)
        self.assertEqual(len(nonces), 300)
        self.assertEqual(len(set(blobs)), 300)

    def test_wrong_passphrase(self):
        blob = age.encrypt(b"secret", PASS, log_n=FAST)
        with self.assertRaises(age.WrongPassphrase):
            age.decrypt(blob, PASS + "x")
        with self.assertRaises(age.WrongPassphrase):
            age.decrypt(blob, "")

    def test_passphrase_must_be_text(self):
        with self.assertRaises(TypeError):
            age.encrypt(b"x", b"bytes", log_n=FAST)
        with self.assertRaises(TypeError):
            age.decrypt(b"x", b"bytes")

    def test_unicode_passphrase(self):
        word = "pässwörd-日本語-ok"
        self.assertEqual(age.decrypt(age.encrypt(b"u", word, log_n=FAST), word), b"u")

    def test_plaintext_is_not_in_the_output(self):
        plain = b"unmistakable-marker-" * 50
        self.assertNotIn(b"unmistakable", age.encrypt(plain, PASS, log_n=FAST))


def header_length(blob):
    """The offset of the payload: just after the line that starts with three dashes."""
    start = blob.index(b"\n--- ") + 1
    return blob.index(b"\n", start) + 1


@needs_crypto
class Tampering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plain = bytes(range(256)) * 600  # 153,600 bytes, three chunks
        cls.blob = age.encrypt(cls.plain, PASS, log_n=FAST)
        cls.cut = header_length(cls.blob)

    def chunks(self):
        body = self.blob[self.cut + 16 :]
        full = CHUNK + 16
        return [body[i : i + full] for i in range(0, len(body), full)]

    def rebuilt(self, chunks):
        return self.blob[: self.cut + 16] + b"".join(chunks)

    def test_the_untouched_file_opens(self):
        self.assertEqual(age.decrypt(self.blob, PASS), self.plain)
        self.assertEqual(len(self.chunks()), 3)

    def test_truncation_at_every_length_from_header_on(self):
        for end in [*range(self.cut + 40), len(self.blob) - 1, len(self.blob) - 17]:
            with self.subTest(end=end), self.assertRaises(age.AgeError):
                age.decrypt(self.blob[:end], PASS)

    def test_truncation_on_a_chunk_boundary_fails(self):
        first, second, _ = self.chunks()
        for kept in ([first], [first, second]):
            with self.subTest(kept=len(kept)), self.assertRaises(age.Malformed):
                age.decrypt(self.rebuilt(kept), PASS)

    def test_reordered_chunks_fail(self):
        a, b, c = self.chunks()
        for order in ([b, a, c], [a, c, b], [c, b, a], [a, a, c], [a, b, b]):
            with self.subTest(), self.assertRaises(age.Malformed):
                age.decrypt(self.rebuilt(order), PASS)

    def test_a_dropped_middle_chunk_fails(self):
        a, _, c = self.chunks()
        with self.assertRaises(age.Malformed):
            age.decrypt(self.rebuilt([a, c]), PASS)

    def test_trailing_bytes_fail(self):
        for extra in (b"\x00", b"junk" * 10, b"x" * (CHUNK + 20)):
            with self.subTest(n=len(extra)), self.assertRaises(age.Malformed):
                age.decrypt(self.blob + extra, PASS)

    def test_an_empty_last_chunk_after_data_fails(self):
        # a stream of full chunks cannot end with an extra empty final chunk
        one = age.encrypt(b"y" * CHUNK, PASS, log_n=FAST)
        with self.assertRaises(age.Malformed):
            age.decrypt(one + b"\x00" * 16, PASS)

    def test_a_flipped_bit_anywhere_in_the_header_fails(self):
        for index in range(self.cut):
            for bit in (0, 3, 7):
                data = bytearray(self.blob)
                data[index] ^= 1 << bit
                with self.subTest(index=index, bit=bit), self.assertRaises(age.AgeError):
                    age.decrypt(bytes(data), PASS)

    def test_a_flipped_bit_in_the_payload_fails(self):
        for index in list(range(self.cut, self.cut + 40)) + list(
            range(len(self.blob) - 40, len(self.blob))
        ):
            data = bytearray(self.blob)
            data[index] ^= 0x01
            with self.subTest(index=index), self.assertRaises(age.Malformed):
                age.decrypt(bytes(data), PASS)
        for index in range(self.cut, len(self.blob), 997):
            data = bytearray(self.blob)
            data[index] ^= 0x80
            with self.subTest(index=index), self.assertRaises(age.Malformed):
                age.decrypt(bytes(data), PASS)

    def test_the_header_mac_is_checked_before_any_payload_work(self):
        data = bytearray(self.blob)
        mac_at = self.blob.index(b"\n--- ") + 5
        data[mac_at] = ord("A") if data[mac_at] != ord("A") else ord("B")
        with (
            mock.patch.object(age, "_open_payload", side_effect=AssertionError("payload opened")),
            self.assertRaisesRegex(age.Malformed, "header"),
        ):
            age.decrypt(bytes(data), PASS)

    def test_a_wrong_passphrase_does_no_payload_work(self):
        with (
            mock.patch.object(age, "_open_payload", side_effect=AssertionError("payload opened")),
            self.assertRaises(age.WrongPassphrase),
        ):
            age.decrypt(self.blob, "nope")

    def test_a_failed_decrypt_returns_no_plaintext(self):
        a, b, _ = self.chunks()
        with self.assertRaises(age.Malformed) as caught:
            age.decrypt(self.rebuilt([a, b]), PASS)
        self.assertNotIn("bytes", repr(caught.exception.__dict__))

    def test_errors_never_carry_the_passphrase(self):
        secret = "a-very-unusual-passphrase-value"
        with self.assertRaises(age.WrongPassphrase) as caught:
            age.decrypt(self.blob, secret)
        self.assertNotIn(secret, str(caught.exception))


@needs_crypto
class WorkFactor(unittest.TestCase):
    def forged(self, log_n):
        blob = age.encrypt(b"x", PASS, log_n=FAST)
        return blob.replace(b" 4\n", f" {log_n}\n".encode(), 1)

    def test_21_is_refused_before_any_scrypt_work(self):
        data = self.forged(21)
        with (
            mock.patch.object(age, "_scrypt", side_effect=AssertionError("scrypt ran")),
            self.assertRaises(age.WorkFactorTooHigh),
        ):
            age.decrypt(data, PASS)

    def test_the_cap_is_a_parameter(self):
        blob = age.encrypt(b"x", PASS, log_n=6)
        with (
            mock.patch.object(age, "_scrypt", side_effect=AssertionError("scrypt ran")),
            self.assertRaises(age.WorkFactorTooHigh),
        ):
            age.decrypt(blob, PASS, max_log_n=5)

    def test_20_reaches_scrypt_and_the_cap_is_inclusive(self):
        data = self.forged(20)
        with (
            mock.patch.object(age, "_scrypt", side_effect=RuntimeError("reached")),
            self.assertRaisesRegex(RuntimeError, "reached"),
        ):
            age.decrypt(data, PASS)

    def test_the_default_cap_is_20(self):
        for log_n in (21, 22, 40, 999):
            with self.subTest(log_n=log_n), self.assertRaises(age.WorkFactorTooHigh):
                age.decrypt(self.forged(log_n), PASS)

    def test_encrypt_refuses_nonsense_work_factors(self):
        for log_n in (0, -1, 21, 22, 30, 31):
            with self.subTest(log_n=log_n), self.assertRaises(ValueError):
                age.encrypt(b"x", PASS, log_n=log_n)

    def test_encrypt_names_the_range_it_accepts(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 20, the most"):
            age.encrypt(b"x", PASS, log_n=21)

    def test_the_highest_accepted_work_factor_reaches_scrypt(self):
        with (
            mock.patch.object(age, "_scrypt", side_effect=RuntimeError("reached")) as scrypt,
            self.assertRaisesRegex(RuntimeError, "reached"),
        ):
            age.encrypt(b"x", PASS, log_n=20)
        self.assertEqual(scrypt.call_args.kwargs["log_n"], 20)


@needs_crypto
class HeaderRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blob = age.encrypt(b"hello", PASS, log_n=FAST)

    def test_a_second_stanza_beside_scrypt_is_refused(self):
        marker = b"\n--- "
        extra = b"\n-> some-other-type arg\nAAAA"
        data = self.blob.replace(marker, extra + marker, 1)
        with self.assertRaisesRegex(age.Malformed, "only"):
            age.decrypt(data, PASS)

    def test_two_scrypt_stanzas_are_refused(self):
        lines = self.blob.split(b"\n")
        doubled = b"\n".join(lines[:3] + lines[1:3] + lines[3:])
        with self.assertRaisesRegex(age.Malformed, "only"):
            age.decrypt(doubled, PASS)

    def test_armor_is_refused(self):
        with self.assertRaises(age.Malformed):
            age.decrypt(
                b"-----BEGIN AGE ENCRYPTED FILE-----\nYWdl\n-----END AGE ENCRYPTED FILE-----\n",
                PASS,
            )

    def test_junk_and_empty_input(self):
        for data in (b"", b"age", b"\n", b"x" * 100000, b"age-encryption.org/v1\n" + b"-> " * 5000):
            with self.subTest(n=len(data)), self.assertRaises(age.Malformed):
                age.decrypt(data, PASS)

    def test_text_instead_of_bytes(self):
        with self.assertRaises(TypeError):
            age.decrypt("text", PASS)
        with self.assertRaises(TypeError):
            age.encrypt("text", PASS)

    def test_crlf_header_is_refused(self):
        with self.assertRaises(age.Malformed):
            age.decrypt(self.blob.replace(b"\n", b"\r\n"), PASS)


def pty_run(argv, passphrase, cwd):
    """Run argv with a controlling terminal and type the passphrase at each prompt."""
    import pty

    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execvp(argv[0], argv)
    seen = ""
    answered = 0
    while True:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        seen += chunk.decode(errors="replace")
        if seen.count("passphrase") > answered and seen.rstrip().endswith(":"):
            answered = seen.count("passphrase")
            os.write(fd, (passphrase + "\n").encode())
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), seen


@needs_crypto
@unittest.skipUnless(shutil.which("age") and hasattr(os, "fork"), "the age tool is not installed")
class AgeTool(unittest.TestCase):
    """The age command as an independent decoder and encoder."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tabstop-age-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def test_age_opens_what_we_write(self):
        for size in (0, 5, CHUNK, CHUNK + 1, 3 * CHUNK + 7):
            with self.subTest(size=size):
                plain = bytes((i * 13) % 256 for i in range(size))
                (self.dir / "in.age").write_bytes(age.encrypt(plain, PASS, log_n=10))
                code, out = pty_run(["age", "-d", "-o", "out.bin", "in.age"], PASS, str(self.dir))
                self.assertEqual(code, 0, out)
                self.assertEqual((self.dir / "out.bin").read_bytes(), plain)
                (self.dir / "out.bin").unlink()

    def test_we_open_what_age_writes(self):
        for size in (0, 5, CHUNK, 3 * CHUNK + 7):
            with self.subTest(size=size):
                plain = os.urandom(size)
                (self.dir / "p.bin").write_bytes(plain)
                (self.dir / "o.age").unlink(missing_ok=True)
                code, out = pty_run(["age", "-p", "-o", "o.age", "p.bin"], PASS, str(self.dir))
                self.assertEqual(code, 0, out)
                self.assertEqual(age.decrypt((self.dir / "o.age").read_bytes(), PASS), plain)

    def test_age_refuses_our_file_with_a_wrong_passphrase(self):
        (self.dir / "in.age").write_bytes(age.encrypt(b"x", PASS, log_n=10))
        code, _ = pty_run(["age", "-d", "-o", "out.bin", "in.age"], "wrong-one", str(self.dir))
        self.assertNotEqual(code, 0)
        self.assertFalse((self.dir / "out.bin").exists() and (self.dir / "out.bin").stat().st_size)


if __name__ == "__main__":
    unittest.main()
