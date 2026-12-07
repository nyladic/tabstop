#!/usr/bin/env python3
"""Benchmark of the read paths on COPIES of a real store. Prints a table as a table and exits 1
  when a target is missed.

Phases (p50/p95 over --runs >= 40 hook runs after 3 warmups; every run is a fresh `tabstop.py
  prompt|hook` process):
  unchanged transcript, appended transcript (about 1 KB per step, bench_session.Session),
    session start, 1x vs 10x unrelated history,
  growth inside the requested project (separate, reported not gated), a reader running in a loop
    (contention), a home-like folder under $HOME
  (headline) and a folder under /tmp (stress), slope per +100 folders and per +10 projects, `-X
    importtime` total, realpath / git_root /
  ownership-walk call counts, and the sys.modules check after a prompt hook.
Without READPATH_NIGHTLY=1 only the quick headline phases run (and only what ran is judged);
  READPATH_NIGHTLY=1 or --full runs everything.
Never touches the live store: refuses anything under ~/.local/share, copies the store (sqlite
  backup) and removes only what it created."""

import argparse
import contextlib
import json
import os
import platform
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_session import SESSION, Session, p95

HEAVY = (
    "tabstop.ingest.codex",
    "tabstop.core.testruns",
    "argparse",
)
HOME_BENCH = Path.home() / ".cache" / "tabstop-bench"
COUNT_CHILD = r"""
import io, json, os, runpy, sys
sys.argv = ["tabstop.py", "prompt"]
sys.stdin = io.StringIO(%(stdin)r)
sys.path.insert(0, %(src)r)
from tabstop.core import projects
counts = {"os.path.realpath": 0, "git_root": 0, "real_owners": 0, "listing": 0}
def wrap(owner, name, key):
    real = getattr(owner, name)
    def counted(*a, **k):
        counts[key] += 1
        return real(*a, **k)
    setattr(owner, name, counted)
wrap(os.path, "realpath", "os.path.realpath")
wrap(projects, "git_root", "git_root")
wrap(projects.Facts, "git_root", "git_root")
wrap(projects, "real_owners", "real_owners")
wrap(projects, "listing", "listing")
stdout, sys.stdout = sys.stdout, io.StringIO()
real_exit = os._exit
def exiting(code=0):  # a hook ends by os._exit, so the result is printed there
    sys.stdout = stdout
    print(json.dumps({"counts": counts, "heavy": [m for m in %(heavy)r if m in sys.modules]}))
    stdout.flush()
    real_exit(code)
os._exit = exiting
try:
    runpy.run_path(%(script)r, run_name="__main__")
except SystemExit:
    pass
exiting(0)  # a command that returned instead of exiting
"""


def refuse_live(path: Path) -> None:
    live = (Path.home() / ".local" / "share").resolve()
    resolved = path.resolve()
    if resolved == live or live in resolved.parents:
        raise SystemExit(f"refusing to run on a store under {live}: pass a copy")


def stats(values):
    return {
        "n": len(values),
        "p50": statistics.median(values) * 1000,
        "p95": p95(values) * 1000,
        "max": max(values) * 1000,
    }


def copy_store(source: Path, dest: Path) -> None:
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    src.backup(dst)
    src.close()
    dst.close()


def composition(path: Path) -> dict:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:

        def q(sql):
            return db.execute(sql).fetchone()[0]

        return {
            "events": q("SELECT count(*) FROM event_rows"),
            "work": q("SELECT count(*) FROM work"),
            "notes": q("SELECT count(*) FROM note_rows"),
            "cwds": q("SELECT count(DISTINCT cwd) FROM event_rows"),
            "projects": q("SELECT count(DISTINCT project) FROM event_rows"),
            "scope": q("SELECT count(*) FROM read_scope"),
        }
    finally:
        db.close()


class Fixture:
    """One store copy, one folder (a git repository) and one growing synthetic transcript."""

    def __init__(self, work: Path, label: str, store: Path, base: Path, scope_extra=()):
        from tabstop.store import connection as store_connection
        from tabstop.store import scope

        self.label, self.work = label, work
        self.db_path = work / f"{label}.db"
        copy_store(store, self.db_path)
        self.folder = base / f"p-{label}"
        (self.folder / ".git").mkdir(parents=True)
        self.folder = str(self.folder.resolve())
        os.environ["TABSTOP_DB"] = str(self.db_path)
        db = store_connection.connect(self.db_path)
        for extra in (self.folder, *scope_extra):
            scope.add_scope(db, extra)
        db.close()
        self.transcripts = work / f"transcripts-{label}"
        self.transcripts.mkdir()
        self.env = {
            **os.environ,
            "TABSTOP_DB": str(self.db_path),
            "TABSTOP_TRANSCRIPTS": str(self.transcripts),
            "TABSTOP_READER": "off",
        }
        self.session = Session(self.transcripts, self.folder)
        self.session.append()
        self.data = json.dumps(
            {"cwd": self.folder, "session_id": SESSION, "transcript_path": str(self.session.path)}
        )
        self.output_bytes = []

    def run(
        self, command: str, runs: int, append: bool, warmups: int = 3, after_stop: bool = False
    ):
        """Time one hook, `runs` times.

        With after_stop, follow the real flow: the reply is appended and the Stop hook (untimed)
        stores it, then Claude Code appends the lone prompt line and the timed prompt hook runs.
        """
        seconds = []
        for i in range(runs + warmups):
            if after_stop:
                self.session.append("assistant")
                subprocess.run(
                    [sys.executable, str(ROOT / "tabstop.py"), "stop"],
                    input=self.data,
                    text=True,
                    capture_output=True,
                    env=self.env,
                    timeout=60,
                )
                self.session.append("user")
            elif append:
                self.session.append()
            began = time.perf_counter()
            done = subprocess.run(
                [sys.executable, str(ROOT / "tabstop.py"), command],
                input=self.data,
                text=True,
                capture_output=True,
                env=self.env,
                timeout=60,
            )
            took = time.perf_counter() - began
            if done.returncode:
                raise SystemExit(f"hook {command} failed: {done.stderr[-300:]}")
            if i >= warmups:
                seconds.append(took)
                self.output_bytes.append(len(done.stdout.encode()))
        return seconds


class Reader:
    """Runs `tabstop.py read` back to back for the duration of a phase (the contention phase); stops

    only the process it started."""

    def __init__(self, env):
        self.env, self.stop, self.proc = {**env, "TABSTOP_READER": "on"}, threading.Event(), None
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.launches = 0

    def loop(self):
        while not self.stop.is_set():
            self.proc = subprocess.Popen(
                [sys.executable, str(ROOT / "tabstop.py"), "read"],
                env=self.env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.launches += 1
            self.proc.wait()

    def __enter__(self):
        self.thread.start()
        time.sleep(1)
        return self

    def __exit__(self, *_):
        self.stop.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.thread.join(30)


def importtime(fix: Fixture, runs=5) -> float:
    totals = []
    for _ in range(runs):
        done = subprocess.run(
            [sys.executable, "-X", "importtime", str(ROOT / "tabstop.py"), "prompt"],
            input=fix.data,
            text=True,
            capture_output=True,
            env=fix.env,
            timeout=60,
        )
        total = 0
        for line in done.stderr.splitlines():
            if line.startswith("import time:") and "self" not in line:
                with contextlib.suppress(ValueError):
                    total += int(line.split("|")[0].split(":")[1])
        totals.append(total / 1000)
    return statistics.median(totals)


def bare_python(runs=20) -> float:
    out = []
    for _ in range(runs):
        began = time.perf_counter()
        subprocess.run([sys.executable, "-c", "pass"], check=True)
        out.append(time.perf_counter() - began)
    return statistics.median(out) * 1000


def count_run(fix: Fixture) -> dict:
    code = COUNT_CHILD % {
        "stdin": fix.data,
        "src": str(ROOT / "src"),
        "script": str(ROOT / "tabstop.py"),
        "heavy": HEAVY,
    }
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=fix.env,
        timeout=60,
        cwd=str(fix.work),
    )
    if done.returncode:
        raise SystemExit(f"count run failed: {done.stderr[-300:]}")
    return json.loads(done.stdout.strip().splitlines()[-1])


def busiest_project(store: Path):
    db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    try:
        for project, _ in db.execute(
            "SELECT project, count(*) c FROM note_rows GROUP BY project ORDER BY c DESC"
        ):
            for cwd, _ in db.execute(
                "SELECT cwd, count(*) c FROM event_rows WHERE project = ? GROUP BY cwd ORDER BY c "
                "DESC",
                (project,),
            ):
                if os.path.isdir(cwd):
                    return (
                        project,
                        cwd,
                        db.execute(
                            "SELECT count(*) FROM note_rows WHERE project = ?", (project,)
                        ).fetchone()[0],
                    )
    finally:
        db.close()
    return None, None, 0


def add_folders(fix: Fixture, base: Path, count: int, projects: bool, tag: str) -> None:
    """Grow F (inventoried folders) or P (projects, each with one folder and one unhidden event) in

    a fixture's store, inside a chosen non-repository folder."""
    from tabstop.store import connection, meta, transactions

    db = connection.connect(fix.db_path)
    try:
        transactions.begin(db)
        for i in range(count):
            folder = base / f"{tag}-{i}"
            folder.mkdir(parents=True, exist_ok=True)
            cwd = str(folder.resolve())
            db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (cwd,))
            if projects:
                project = str(uuid.uuid4())
                seq = meta.next_seq(db)
                ref = f"slope-{tag}-{i}"
                db.execute(
                    "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
                    (cwd, project),
                )
                cols = [c[1] for c in db.execute("PRAGMA table_info(event_rows)") if c[1] != "id"]
                row = {
                    "ref": ref,
                    "session": ref,
                    "project": project,
                    "root": cwd,
                    "cwd": cwd,
                    "turn": 1,
                    "hidden": 0,
                    "at": "2026-11-01T10:00:00+00:00",
                    "who": "you",
                    "how": "typed",
                    "text": "slope event",
                    "byte": 0,
                    "at_key": "2026-11-01T10:00:00.000000Z",
                    "seq": seq,
                }
                db.execute(
                    f"INSERT INTO event_rows ({','.join(cols)}) VALUES "
                    f"({','.join('?' * len(cols))})",
                    [row.get(c, 0 if c in ("private",) else "") for c in cols],
                )
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def hardware() -> str:
    cpu = ""
    with contextlib.suppress(OSError, StopIteration), open("/proc/cpuinfo") as info:
        cpu = next(line.split(":", 1)[1].strip() for line in info if line.startswith("model name"))
    return (
        f"{platform.system()} {platform.release()}, {cpu or platform.machine()}, "
        f"{os.cpu_count()} cpus, Python {platform.python_version()}"
    )


def parse_options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--store", required=True, help="a COPY of a real store (it is copied again, never written)"
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=40,
        help="runs per phase after 3 warmups (the gate needs at least 40)",
    )
    parser.add_argument(
        "--full", action="store_true", help="every phase; READPATH_NIGHTLY=1 does the same"
    )
    parser.add_argument("--json", help="also write the measurements here")
    return parser.parse_args()


def measure_unchanged(results: dict, work: Path, store: Path, runs: int, bases) -> Fixture:
    """Time the headline phases, and return the home-like fixture they used."""
    home_base, tmp_base = bases
    results["bare python3 -c pass (ms)"] = bare_python()
    h1 = Fixture(work, "h1", store, home_base)
    results["home 1x unchanged"] = stats(h1.run("prompt", runs, append=False))
    results["home 1x appended"] = stats(h1.run("prompt", runs, append=True))
    results["home 1x after stop"] = stats(h1.run("prompt", runs, append=False, after_stop=True))
    results["home 1x session"] = stats(h1.run("hook", runs, append=False))
    results["importtime total (ms)"] = importtime(h1)
    counts = count_run(h1)
    results["counts"] = counts["counts"]
    results["heavy modules after prompt"] = counts["heavy"]
    results["output bytes (median)"] = statistics.median(h1.output_bytes)
    t1 = Fixture(work, "t1", store, tmp_base)
    results["tmp 1x appended"] = stats(t1.run("prompt", runs, append=True))
    results["tmp 1x after stop"] = stats(t1.run("prompt", runs, append=False, after_stop=True))
    return h1


def measure_growth(results: dict, work: Path, store: Path, runs: int, h1: Fixture, home_base):
    """Time the hooks on a store grown tenfold, and with a reader running."""
    grown = work / "g10.db"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "grow_store.py"),
            "--store",
            str(store),
            "--out",
            str(grown),
            "--factor",
            "10",
        ],
        check=True,
        capture_output=True,
    )
    results["store 10x"] = composition(grown)
    h10 = Fixture(work, "h10", grown, home_base)
    results["home 10x appended"] = stats(h10.run("prompt", runs, append=True))
    results["home 10x session"] = stats(h10.run("hook", runs, append=False))
    h10.db_path.unlink()
    with Reader(h1.env) as reader:
        results["home 1x appended, reader running"] = stats(h1.run("prompt", runs, append=True))
        results["reader launches"] = reader.launches


def measure_in_project(results: dict, notes: list, work: Path, store: Path, runs: int, bases):
    """Grow only the busiest project and time the hook inside its own folder."""
    home_base, comp = bases
    project, cwd, _ = busiest_project(store)
    if project:
        pstore = work / "p10.db"
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "grow_store.py"),
                "--store",
                str(store),
                "--out",
                str(pstore),
                "--factor",
                "10",
                "--mode",
                "project",
                "--project",
                project,
            ],
            check=True,
            capture_output=True,
        )
        added = composition(pstore)["notes"] - comp["notes"]
        pair = {}
        for name, source in (("1x", store), ("10x", pstore)):
            fx = Fixture(work, f"in{name}", source, home_base)
            # point the synthetic session at the project's own folder (authorized by scope);
            # the git repository there is only read
            from tabstop.store import db as database

            db = database.connect(fx.db_path)
            database.add_scope(db, cwd)
            db.close()
            fx.session = Session(fx.transcripts / "in", cwd)
            fx.session.append()
            fx.data = json.dumps(
                {"cwd": cwd, "session_id": SESSION, "transcript_path": str(fx.session.path)}
            )
            pair[name] = stats(fx.run("prompt", runs, append=True))
        results["in-project 1x appended"], results["in-project 10x appended"] = (
            pair["1x"],
            pair["10x"],
        )
        results["in-project notes added"] = added
    else:
        notes.append(
            "in-project growth skipped: no project folder with notes exists on this machine"
        )


def measure_slopes(results: dict, work: Path, store: Path, runs: int, home_base):
    """Time a fixed-size store with more inventoried folders and more projects."""
    slope_runs = max(20, runs // 2)
    slope_root = home_base / "slope"
    slope_root.mkdir()

    # the two sizes run interleaved, one hook each in turn, so a drift in CPU state between
    # phases cannot look like a slope
    def paired(label, count, projects):
        small = Fixture(work, f"{label}0", store, home_base, scope_extra=(str(slope_root),))
        large = Fixture(work, f"{label}1", store, home_base, scope_extra=(str(slope_root),))
        add_folders(large, slope_root, count, projects, label)
        a, b = [], []
        for i in range(slope_runs + 3):
            for fx, into in ((small, a), (large, b)):
                fx.session.append()
                began = time.perf_counter()
                subprocess.run(
                    [sys.executable, str(ROOT / "tabstop.py"), "prompt"],
                    input=fx.data,
                    text=True,
                    capture_output=True,
                    env=fx.env,
                    timeout=60,
                )
                if i >= 3:
                    into.append(time.perf_counter() - began)
        return stats(a), stats(b), large

    base, more_f, _ = paired("f", 200, False)
    results["slope folders: +200"] = {
        "base": base,
        "grown": more_f,
        "ms_per_folder": (more_f["p50"] - base["p50"]) / 200,
    }
    base_p, more_p, sp = paired("p", 20, True)
    per_folder = results["slope folders: +200"]["ms_per_folder"]
    gross = (more_p["p50"] - base_p["p50"]) / 20
    results["slope projects: +20"] = {
        "base": base_p,
        "grown": more_p,
        "ms_per_project_gross": gross,
        "ms_per_project": gross - max(per_folder, 0),
    }
    results["slope counts (+20 projects)"] = count_run(sp)["counts"]


def core_verdicts(results: dict, row) -> None:
    """Judge the headline phases against their targets."""

    def f(s):
        return f"p50 {s['p50']:.0f} ms, p95 {s['p95']:.0f} ms"

    row(
        "Prompt hook, home-like, 1x, appended",
        "p95 <= 110 ms",
        f(results["home 1x appended"]),
        results["home 1x appended"]["p95"] <= 110,
    )
    row(
        "Prompt hook, home-like, 1x, after Stop (lone prompt line)",
        "(reported)",
        f(results["home 1x after stop"]),
        True,
    )
    if "tmp 1x after stop" in results:
        row(
            "Prompt hook under /tmp, after Stop",
            "(reported)",
            f(results["tmp 1x after stop"]),
            True,
        )
    row(
        "Prompt hook, home-like, 1x, unchanged", "(reported)", f(results["home 1x unchanged"]), True
    )
    row(
        "Prompt hook, folder under /tmp",
        "p95 <= 130 ms",
        f(results["tmp 1x appended"]),
        results["tmp 1x appended"]["p95"] <= 130,
    )
    row(
        "Appended over unchanged (home, 1x)",
        "p50 <= 10 ms",
        f"{results['home 1x appended']['p50'] - results['home 1x unchanged']['p50']:+.0f} ms (p95 "
        f"{results['home 1x appended']['p95'] - results['home 1x unchanged']['p95']:+.0f})",
        results["home 1x appended"]["p50"] - results["home 1x unchanged"]["p50"] <= 10,
    )
    row(
        "Session-start hook, home-like, 1x",
        "p95 <= 150 ms",
        f(results["home 1x session"]),
        results["home 1x session"]["p95"] <= 150,
    )
    c = results["counts"]
    row(
        "Unchanged transcript: ownership walks",
        "<= 1",
        f"real_owners {c['real_owners']}, listing {c['listing']}, realpath "
        f"{c['os.path.realpath']}, git_root {c['git_root']}",
        c["real_owners"] <= 1,
    )
    row(
        "sys.modules after prompt",
        "none of " + ", ".join(m.split(".")[-1] for m in HEAVY),
        "none"
        if not results["heavy modules after prompt"]
        else ", ".join(results["heavy modules after prompt"]),
        not results["heavy modules after prompt"],
    )
    row(
        "Bare `python3 -c pass`",
        "(reported)",
        f"{results['bare python3 -c pass (ms)']:.0f} ms",
        True,
    )
    row(
        "Imports in a prompt hook (-X importtime total)",
        "<= 30 ms (budget)",
        f"{results['importtime total (ms)']:.0f} ms",
        results["importtime total (ms)"] <= 30,
    )
    row("Output size (median)", "(reported)", f"{results['output bytes (median)']:.0f} bytes", True)


def scale_verdicts(results: dict, row) -> None:
    """Judge the full-run phases against their targets."""

    def f(s):
        return f"p50 {s['p50']:.0f} ms, p95 {s['p95']:.0f} ms"

    a, b = results["home 1x appended"], results["home 10x appended"]
    row(
        "Prompt p95, 10x unrelated history, home-like",
        "within 15 ms of 1x",
        f"{f(b)} ({b['p95'] - a['p95']:+.0f} ms)",
        b["p95"] - a["p95"] <= 15,
    )
    a, b = results["home 1x session"], results["home 10x session"]
    row(
        "Session-start p95, 10x unrelated history",
        "within 25 ms of 1x",
        f"{f(b)} ({b['p95'] - a['p95']:+.0f} ms)",
        b["p95"] - a["p95"] <= 25,
    )
    r = results["home 1x appended, reader running"]
    row(
        "Prompt hook with a reader running (home, 1x)",
        "(reported; hook p95 <= 110)",
        f"{f(r)}, {results['reader launches']} reader launches",
        r["p95"] <= 110,
    )
    if "in-project 10x appended" in results:
        a, b = results["in-project 1x appended"], results["in-project 10x appended"]
        added = max(results["in-project notes added"], 1)
        row(
            "In-project growth: 10x the project's notes",
            "(reported)",
            f"p95 {a['p95']:.0f} -> {b['p95']:.0f} ms; "
            f"{(b['p50'] - a['p50']) / added * 100:+.2f} ms p50 per +100 notes ({added:,} "
            "added)",
            True,
        )
    s = results["slope folders: +200"]
    row(
        "Slope per inventoried folder",
        "<= 0.1 ms",
        f"{s['ms_per_folder']:.3f} ms (p50 {s['base']['p50']:.0f} -> {s['grown']['p50']:.0f} "
        "ms over +200)",
        s["ms_per_folder"] <= 0.1,
    )
    s = results["slope projects: +20"]
    row(
        "Slope per project (net of its folder)",
        "<= 0.2 ms",
        f"{s['ms_per_project']:.3f} ms (gross {s['ms_per_project_gross']:.3f}; p50 "
        f"{s['base']['p50']:.0f} -> {s['grown']['p50']:.0f} ms over +20)",
        s["ms_per_project"] <= 0.2,
    )


def print_table(verdicts: list, notes: list) -> None:
    width = max(len(v[0]) for v in verdicts)
    print(
        f"\n| {'Measure':<{width}} | Target | Measured | Verdict "
        f"|\n|{'-' * (width + 2)}|---|---|---|"
    )
    for name, target, measured, ok in verdicts:
        print(f"| {name:<{width}} | {target} | {measured} | {'ok' if ok else 'MISSED'} |")
    for note in notes:
        print("note:", note)


def main() -> int:
    options = parse_options()
    store = Path(options.store)
    refuse_live(store)
    if not store.exists():
        raise SystemExit(f"no such store: {store}")
    full = options.full or bool(os.environ.get("READPATH_NIGHTLY"))
    runs = options.runs
    gate = runs >= 40
    work = Path(tempfile.mkdtemp(prefix="tabstop-bench-work-"))
    created_root = not HOME_BENCH.exists()
    HOME_BENCH.mkdir(parents=True, exist_ok=True)
    home_base = Path(tempfile.mkdtemp(prefix="run-", dir=HOME_BENCH))
    tmp_base = Path(tempfile.mkdtemp(prefix="tabstop-bench-tmp-"))
    results, notes = {}, []
    try:
        comp = composition(store)
        print(
            f"hardware: {hardware()}\nstore: {store.name}: "
            + ", ".join(f"{v:,} {k}" for k, v in comp.items())
            + f"\nruns: {runs} after 3 warmups; gate {'on' if gate else 'OFF (runs < 40)'}; "
            f"phases: {'full' if full else 'quick'}",
            flush=True,
        )
        h1 = measure_unchanged(results, work, store, runs, (home_base, tmp_base))
        if full:
            measure_growth(results, work, store, runs, h1, home_base)
            measure_in_project(results, notes, work, store, runs, (home_base, comp))
            measure_slopes(results, work, store, runs, home_base)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(home_base, ignore_errors=True)
        shutil.rmtree(tmp_base, ignore_errors=True)
        if created_root:
            with contextlib.suppress(OSError):
                HOME_BENCH.rmdir()

    verdicts = []

    def row(name, target, measured, ok):
        verdicts.append((name, target, measured, ok))

    core_verdicts(results, row)
    if full:
        scale_verdicts(results, row)
    print_table(verdicts, notes)
    if options.json:
        Path(options.json).write_text(json.dumps(results, indent=1, default=str))
    missed = [v[0] for v in verdicts if not v[3]]
    if not gate:
        print("\nruns < 40: not a gate; exit code 0 regardless")
        return 0
    print(
        "\n"
        + (
            f"MISSED: {len(missed)} target(s): " + "; ".join(missed)
            if missed
            else "all targets met"
        )
    )
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
