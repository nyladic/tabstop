# age test vectors (C2SP CCTV)

Untrusted data. Tests read these files as bytes and never run them.

- Source: https://github.com/C2SP/CCTV/tree/main/age/testdata (commit b88c4b206254ac543df240097e0f1fcc6a664821, fetched 5 December 2026)
- Format of a file: a text header of `key: value` lines, an empty line, then the age file.
- License: the CCTV project offers its test vectors under Zero-Clause BSD, CC0 1.0 or Unlicense, to your choice (see the README of the age folder at the source).
- Kept: the 23 passphrase vectors named `scrypt*`, byte for byte. Left out: `scrypt_and_x25519`, because its header holds an X25519 secret identity that secret scanners flag, and the `stream_*` vectors, because they need an X25519 identity. The STREAM cases are covered by tests built in `tests/test_sync_age.py`.
