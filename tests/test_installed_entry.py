"""The installed `tabstop` command goes through the same door as the hooks, so a hook run by it
never fails the session."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from readlib import Case, new

ROOT = Path(__file__).resolve().parent.parent
SENTENCES = {
    "hook": "Tabstop could not load this project's notes. To see them, run tabstop status.",
    "prompt": "Tabstop could not check for changes.",
}


def install(into: Path) -> Path:
    """Install a copy of the package into a fresh virtual environment and return its console
    script."""
    source = into / "source"
    source.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE", "MANIFEST.in"):
        shutil.copy(ROOT / name, source / name)
    shutil.copytree(
        ROOT / "src", source / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info")
    )
    venv = into / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", str(venv)], check=True, capture_output=True, timeout=120
    )
    python = venv / ("Scripts" if os.name == "nt" else "bin") / "python"
    for extra in (
        ["--no-build-isolation"],
        [],
    ):  # offline with this interpreter's setuptools first, a normal isolated build otherwise
        done = subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--disable-pip-version-check",
                *extra,
                str(source),
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if done.returncode == 0:
            break
    else:
        raise unittest.SkipTest("could not build the package here: " + done.stderr[-200:])
    return python.parent / ("tabstop.exe" if os.name == "nt" else "tabstop")


class InstalledEntry(Case):
    @new
    def test_installed_command_never_fails_a_hook(self):
        if self.E.package != "tabstop":
            self.skipTest("the packaged command is the current implementation's")
        with tempfile.TemporaryDirectory(
            dir=Path.home() / ".cache" if (Path.home() / ".cache").is_dir() else None
        ) as tmpdir:
            tmp = Path(tmpdir)
            command = install(tmp)
            site = tmp / "site"
            site.mkdir()
            (site / "sitecustomize.py").write_text(
                "import sys\nfor name in ('session', 'prompt', 'catchup'):\n"
                "    sys.modules['tabstop.hooks.' + name] = None  # any import of it raises\n"
            )
            env = {
                **os.environ,
                "TABSTOP_DB": str(tmp / "hook.db"),
                "HOME": str(tmp),
                "PYTHONPATH": str(site),
                "TABSTOP_READER": "off",
                "TABSTOP_TRANSCRIPTS": str(tmp / "transcripts"),
                "CLAUDE_CONFIG_DIR": str(tmp / ".claude"),
            }
            stdin = json.dumps(
                {"cwd": str(tmp), "session_id": "none", "transcript_path": str(tmp / "none.jsonl")}
            )
            for name in ("hook", "prompt", "stop"):
                done = subprocess.run(
                    [str(command), name],
                    input=stdin,
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=60,
                    cwd=str(tmp),
                )
                self.assertEqual(done.returncode, 0, f"{name}: {done.stderr[-300:]}")
                self.assertNotIn("Traceback", done.stderr, name)
                if name == "stop":
                    self.assertEqual(done.stdout, "")
                else:
                    self.assertEqual(
                        json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"],
                        SENTENCES[name],
                    )
            clean = {
                k: v for k, v in env.items() if k != "PYTHONPATH"
            }  # without the forced failure the same command still runs ordinary commands
            done = subprocess.run(
                [str(command), "--version"],
                capture_output=True,
                text=True,
                env=clean,
                timeout=60,
                cwd=str(tmp),
            )
            self.assertEqual(done.returncode, 0, done.stderr[-300:])


if __name__ == "__main__":
    unittest.main()
