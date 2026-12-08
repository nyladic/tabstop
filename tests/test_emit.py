"""Only cli/emit.py writes to stdout, stderr or the terminal, and no module starts claude.

The check reads the source with ast, so nothing runs. Outside those two modules it fails on a
call of print or input, any use of sys.stdout, sys.stderr, sys.__stdout__ or sys.__stderr__, a
call of os.write, an import of logging, an open of a terminal device, and a subprocess call that
names claude or neither captures nor discards its output. Mutants prove each rule bites.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import unittest
from pathlib import Path
from unittest import mock

from tabstop.cli import emit

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"
WRITER = "cli/emit.py"
STREAMS = {"stdout", "stderr", "__stdout__", "__stderr__"}
SUBPROCESS = {"run", "Popen", "call", "check_call", "check_output"}
TERMINALS = ("/dev/tty", "/dev/console", "CON")
QUIET = {"DEVNULL", "PIPE"}


def names_claude(node: ast.AST) -> bool:
    return any(isinstance(part, ast.Constant) and part.value == "claude" for part in ast.walk(node))


def breaches(tree: ast.AST, path: str) -> list[str]:  # noqa: C901, PLR0912 (one rule per branch)
    found = []
    writer = path == WRITER
    for node in ast.walk(tree):
        line = f"{path}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names]
            module = getattr(node, "module", None) or ""
            if "logging" in names or module.startswith("logging"):
                found.append(f"{line} imports logging")
        if writer:
            continue
        if (
            isinstance(node, ast.Attribute)
            and node.attr in STREAMS
            and isinstance(node.value, ast.Name)
            and node.value.id == "sys"
        ):
            found.append(f"{line} uses sys.{node.attr}")
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in ("print", "input"):
            found.append(f"{line} calls {func.id}")
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "write"
            and isinstance(func.value, ast.Name)
            and func.value.id == "os"
        ):
            found.append(f"{line} calls os.write")
        if isinstance(func, ast.Name) and func.id == "open" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and str(first.value).startswith(TERMINALS):
                found.append(f"{line} opens a terminal")
        called = ""
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            called = func.attr if func.value.id == "subprocess" else ""
        if called in SUBPROCESS and called:
            if names_claude(node):
                found.append(f"{line} starts claude")
            elif called != "Popen" and not output_handled(node):
                found.append(f"{line} runs a subprocess that writes to the terminal")
            elif called == "Popen" and not output_handled(node):
                found.append(f"{line} starts a process that writes to the terminal")
    return found


def scan(sources: dict[str, str]) -> list[str]:
    found = []
    for path, text in sources.items():
        found += breaches(ast.parse(text), path)
    return found


def source_tree() -> dict[str, str]:
    return {str(path.relative_to(SRC)): path.read_text() for path in sorted(SRC.rglob("*.py"))}


def output_handled(call: ast.Call) -> bool:
    """True when the call captures or discards both its stdout and its stderr."""
    words = {word.arg: word.value for word in call.keywords}
    if isinstance(words.get("capture_output"), ast.Constant) and words["capture_output"].value:
        return True

    def quiet(name: str) -> bool:
        value = words.get(name)
        if isinstance(value, ast.Attribute) and value.attr in QUIET:
            return True
        return isinstance(value, ast.Attribute) and value.attr == "STDOUT" and name == "stderr"

    return quiet("stdout") and quiet("stderr")


class OnlyEmitWrites(unittest.TestCase):
    def test_only_emit_writes_and_nothing_runs_claude(self):
        self.assertEqual(scan(source_tree()), [])

    def test_mutants_are_caught(self):
        base = "import os\nimport subprocess\nimport sys\n"
        mutants = {
            "print": "print('x')\n",
            "alias": "w = sys.stdout.write\nw('x')\n",
            "dunder": "sys.__stdout__.write('x')\n",
            "os.write": "os.write(1, b'x')\n",
            "inherits": "subprocess.run(['git', 'log'])\n",
            "half": "subprocess.run(['git', 'log'], stdout=subprocess.PIPE)\n",
            "claude": "subprocess.run(['claude', '-p'], capture_output=True)\n",
            "popen": "subprocess.Popen(['git'])\n",
            "tty": "open('/dev/tty', 'w')\n",
            "logging": "import logging\n",
            "input": "input('?')\n",
        }
        for name, body in mutants.items():
            with self.subTest(name):
                self.assertTrue(scan({"core/x.py": base + body}), name)

    def test_quiet_calls_pass(self):
        body = (
            "import subprocess\n"
            "subprocess.run(['git'], capture_output=True)\n"
            "subprocess.run(['git'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        )
        self.assertEqual(scan({"core/x.py": body}), [])

    def test_emit_may_write(self):
        self.assertEqual(scan({WRITER: "import sys\nsys.stdout.write('x')\n"}), [])


class Stream:
    def __init__(self, fails):
        self.fails = fails
        self.flushed = 0

    def flush(self):
        self.flushed += 1
        if self.fails:
            raise BrokenPipeError


class FlushEach(unittest.TestCase):
    """The case table of the hook's final flush. Each row: (stdout fails, stderr fails) and the
    literal count of reported errors, with both streams flushed once in every row."""

    def test_table(self):
        rows = [(False, False, 0), (True, False, 1), (False, True, 1), (True, True, 2)]
        for out_fails, err_fails, errors in rows:
            with self.subTest(out=out_fails, err=err_fails):
                out, err, reported = Stream(out_fails), Stream(err_fails), []
                note = reported.append
                with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
                    emit.flush_each(lambda note=note: note(1))
                self.assertEqual((out.flushed, err.flushed, len(reported)), (1, 1, errors))


if __name__ == "__main__":
    unittest.main()
