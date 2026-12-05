"""Moving a project's notes to another machine: an encrypted bundle, and later sync.

Nothing in this package is loaded by a hook. `cryptography` is imported only where a key is made or
used, so Tabstop's core keeps no runtime dependency."""
