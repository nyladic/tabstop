"""Run the acceptance tests of one tag: python tests/tagrun.py preserves|api|new|all [-v] [-j N]
[module ...]. Prints the id and traceback of each failure, then a one-line digest per
failure class. READPATH_IMPL=legacy / READPATH_API=legacy change what is under test (see
readlib.py).

-j N splits the run by module over N worker processes (-j auto is the CPU count minus 2, at least
1). Each worker is this script run on its share, with its own TABSTOP_DB and its own TMPDIR. The
store of worker N is in the folder TABSTOP_DB.wN, so the imports and backups folders Tabstop keeps
beside the store are the worker's own as well. Shares are balanced by each module's time in the
last run, kept in TABSTOP_DB.times.json, or by test counts when there are none, and a module
heavier than an even share is split into parts by test class. The tests in SERIAL run alone after
the others. Without -j the run is one process, as before.

Each worker folder holds a marker with its run's id, and the worker keeps a lock on that marker
until it exits, even when its tagrun is killed. A run never deletes or reuses a worker folder
whose lock is held, deletes at the end only the folders that carry its own id, and refuses a
TABSTOP_DB inside another run's worker folder. Each worker leads its own process group, which
tagrun kills when it gets SIGINT or SIGTERM."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import collections
import contextlib
import faulthandler
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(HERE.parent / "src"))  # so a module that imports tabstop first loads alone

# Modules and test classes whose tests run alone after the parallel phase, with the machine to
# themselves. A test matches by its class or by the class that defines its method, wherever the
# class is imported. Most assert a wall-clock budget that a machine busy with other workers misses.
SERIAL = {
    "test_proof": "a hook on a 150,000-row store must answer within 1 second and a proof read "
    "cut off by its deadline must return within 0.6 seconds",
    "test_reader": "a hook over a 40,000-line transcript must finish inside HOOK_SECONDS and a "
    "read behind a locked store must give up within 1 second",
    "test_continuity.TheProofScript": "the proof starts real hooks, and a hook gives up after "
    "HOOK_SECONDS (5) with a sentence in place of the card, which a machine busy with other "
    "workers can cause three times running",
    "test_hook_imports": "the nightly check (READPATH_NIGHTLY=1) times importing the hook entry "
    "in a new process against a 45 ms budget",
    "test_card": "the nightly check times building the card against a 0.3 second budget",
    "test_schema10": "the nightly check times the write triggers against a bound on their overhead",
    "test_stop": "the stop hook must give up within 2.5 seconds with its deadline patched to 0.4",
    "test_agents.Reading": "an agent read must give up within 2 seconds",
    "test_codex.Index": "a locked index read must give up within 2 seconds",
    "test_codex.FirstRecord": "an unfinished first record must be given up within 2 seconds",
    "test_output_fixes.LastCommit": "the screen must not wait for a git that sleeps 8 seconds",
    "test_card_git.Deadline": "a hung git may add at most 1.3 seconds to the hook",
    "test_card_git.Pointers": "the hook must answer within 3 seconds beside a pipe nobody writes",
    "test_card_review.Stdin": "a git that is given input must be done within 1 second",
    "test_card_review.Huge": "the hook must answer within 3 seconds beside a git with huge output",
    "test_hook_perf.CleaningBound": "a thousand notes must be cleaned within 1.5 seconds",
    "test_git_reads.OverviewBudget": "a lookup with a 0.4 second deadline must end within 0.8",
    "test_public_hygiene": "it reads every untracked file in the checkout, which includes the "
    "scratch folders tests/outside.py makes there while other workers run",
}


# A worker that goes this long without finishing a test, or starting its first, is stuck. It prints
# every thread's stack and exits, so the run fails in minutes and the log names the test, in place
# of waiting for the CI limit. This is what CPython's own runner does (`-m test --timeout` dumps
# the stacks with faulthandler.dump_traceback_later(exit=True)) and pytest-timeout's thread method.
# The slowest test is test_readview_equiv's randomized one, 127 seconds alone and over 300 beside
# nine other workers on a 16 core Linux machine, and a CI runner is slower, so 15 minutes without a
# test ending is seven times its time alone. TAGRUN_TIMEOUT changes it, in seconds, and tagrun
# refuses a value that is not a finite number above 0, since nan and inf would turn it off.
STUCK_SECONDS = 900.0


def stuck_seconds() -> float:
    text = os.environ.get("TAGRUN_TIMEOUT")
    if text is None:
        return STUCK_SECONDS
    try:
        seconds = float(text)
    except ValueError:
        seconds = math.nan
    if not (math.isfinite(seconds) and seconds > 0):
        raise SystemExit(
            f"tagrun: TAGRUN_TIMEOUT wants a finite number of seconds above 0, not {text!r}"
        )
    return seconds


def arm() -> None:
    seconds = stuck_seconds()
    if seconds > 0:
        faulthandler.dump_traceback_later(seconds, exit=True, file=sys.stderr)


def disarm() -> None:
    faulthandler.cancel_dump_traceback_later()


class Watched(unittest.TextTestResult):
    """A result that arms the watchdog at each test's start and end, so the clock is the time since
    the last progress, and names a test that starts in the log of a hung run."""

    def startTest(self, test):
        arm()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        arm()


def watched_runner(verbose: bool, devnull):
    return unittest.TextTestRunner(
        stream=sys.stderr if verbose else devnull,
        verbosity=2 if verbose else 0,
        resultclass=Watched,
    )


MARK = ".tagrun-worker"  # in a worker folder: its run's id, and the lock its worker holds
LOCK_FD = "TAGRUN_LOCK_FD"  # how a worker learns which inherited file is its folder's lock


def locking():
    """fcntl where there is flock, else None (Windows, where CI runs only a smoke test)."""
    try:
        import fcntl
    except ImportError:
        return None
    return fcntl


class Stopped(Exception):
    """tagrun got SIGINT or SIGTERM."""


def stop_on_signal(signum, _frame):
    raise Stopped(signum)


def runs_alone(test) -> bool:
    own = type(test)
    defining = next((c for c in own.__mro__ if test._testMethodName in vars(c)), own)
    return any(
        c.__module__ in SERIAL or f"{c.__module__}.{c.__qualname__}" in SERIAL
        for c in (own, defining)
    )


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def tag_of(test) -> str:
    method = getattr(test, test._testMethodName, None)
    return getattr(method, "tag", None) or getattr(type(test), "tag", None) or "untagged"


def classes_of(result) -> collections.Counter:
    kinds = collections.Counter()
    for test, trace in result.failures + result.errors:
        last = [line for line in trace.strip().splitlines() if line.strip()][-1]
        kinds[(test.__class__.__module__, last[:110])] += 1
    return kinds


def details_of(result) -> list:
    """Each failed or errored test as [id, full traceback], for the log of a run."""
    return [[test.id(), trace.rstrip()] for test, trace in result.failures + result.errors]


def print_details(details) -> None:
    """The id and the whole traceback of every failure, so a CI log names its test."""
    for ident, trace in details:
        print(f"FAILED {ident}\n{trace}\n")


def summary(want, ran, failures, errors, kinds) -> None:
    print(f"TAG {want}: ran {ran}, failures {failures}, errors {errors}")
    for (module, reason), count in sorted(kinds.items(), key=lambda kv: -kv[1])[:25]:
        print(f"  {count:3d} {module}: {reason}")


def take_options(argv):
    """Take -j N (or -jN) and a worker's --report PATH out of argv."""
    rest, jobs, report = [], None, None
    args = iter(argv)
    for arg in args:
        if arg == "-j":
            jobs = next(args, None)
            if jobs is None:
                raise SystemExit("tagrun: -j needs a number of workers or auto")
        elif arg.startswith("-j"):
            jobs = arg[2:]
        elif arg == "--report":
            report = next(args)
        else:
            rest.append(arg)
    if jobs is None:
        return None, report, rest
    if jobs == "auto":
        return max(1, (os.cpu_count() or 1) - 2), report, rest
    if not jobs.isdigit() or int(jobs) < 1:
        raise SystemExit(f"tagrun: -j wants a number of workers or auto, not {jobs!r}")
    return int(jobs), report, rest


def main(argv):
    stuck_seconds()
    jobs, report, argv = take_options(argv)
    if report:
        return worker(argv, Path(report))
    if jobs is not None:
        return parallel(argv, jobs)
    want = argv[0] if argv else "all"
    verbose = "-v" in argv
    modules = [a for a in argv[1:] if not a.startswith("-")]
    pattern = "test_*.py"
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    if modules:
        for name in modules:
            suite.addTests(loader.loadTestsFromName(name))
    else:
        suite.addTests(loader.discover(str(HERE), pattern=pattern, top_level_dir=str(HERE)))
    chosen = unittest.TestSuite(t for t in flatten(suite) if want == "all" or tag_of(t) == want)
    with open(os.devnull, "w") as devnull:
        result = watched_runner(verbose, devnull).run(chosen)
        disarm()
    print_details(details_of(result))
    summary(want, result.testsRun, len(result.failures), len(result.errors), classes_of(result))
    return 0 if result.wasSuccessful() else 1


def worker(argv, report: Path) -> int:
    """Run each named module of one share in turn, and write the counts, the failure classes and
    each module's time to report as JSON."""
    # A whole run imports every module into one process, and the first ones put src on sys.path
    # for all that follow. Seventeen modules lean on that, so a worker puts it there first.
    sys.path.insert(0, str(HERE.parent / "src"))
    fcntl, held = locking(), os.environ.pop(LOCK_FD, None)
    if fcntl and held:
        # The lock tagrun took on this folder's marker, inherited. This process holds it to its
        # end, so no run deletes or reuses the folder while this worker uses it.
        fcntl.flock(int(held), fcntl.LOCK_EX | fcntl.LOCK_NB)
    want = argv[0] if argv else "all"
    verbose = "-v" in argv
    alone = "--alone" in argv  # this worker runs only the tests of SERIAL classes, else only others
    loader = unittest.TestLoader()
    totals = {"ran": 0, "failures": 0, "errors": 0, "kinds": collections.Counter(), "seconds": {}}
    details = []
    ok = True
    with open(os.devnull, "w") as devnull:
        for name in [a for a in argv[1:] if not a.startswith("-")]:
            began = time.monotonic()
            module, _, part = name.partition("#")
            print(f"tagrun: {os.getpid()} starts {name}", file=sys.stderr, flush=True)
            arm()
            tests = [
                t
                for t in flatten(loader.loadTestsFromName(module))
                if (want == "all" or tag_of(t) == want) and runs_alone(t) == alone
            ]
            chosen = unittest.TestSuite(one_part(tests, part) if part else tests)
            result = watched_runner(verbose, devnull).run(chosen)
            disarm()
            spent = time.monotonic() - began
            totals["seconds"][module] = round(totals["seconds"].get(module, 0) + spent, 3)
            totals["ran"] += result.testsRun
            totals["failures"] += len(result.failures)
            totals["errors"] += len(result.errors)
            totals["kinds"].update(classes_of(result))
            details += details_of(result)
            ok = ok and result.wasSuccessful()
    totals["kinds"] = [[module, reason, n] for (module, reason), n in totals["kinds"].items()]
    report.write_text(json.dumps({**totals, "details": details, "ok": ok}))
    return 0 if ok else 1


def one_part(tests, part: str):
    """Part "k/m" of a module's tests, split by whole test classes so class fixtures still run once
    per class. Classes go heaviest first, each to the lightest of m bins, and the run takes bin k.
    Every worker loads the same module in the same order, so the m parts hold each test once."""
    number, parts = (int(n) for n in part.split("/"))
    classes = {}
    for test in tests:
        classes.setdefault(f"{type(test).__module__}.{type(test).__qualname__}", []).append(test)
    bins = [[] for _ in range(parts)]
    for _, members in sorted(classes.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        min(bins, key=len).extend(members)
    return bins[number - 1]


def count_tests(name: str) -> int:
    """How many tests a module defines, read from its source, to balance a run with no times."""
    source = HERE / f"{name.split('.', maxsplit=1)[0]}.py"
    try:
        return max(1, len(re.findall(r"^\s+def test_", source.read_text(), re.MULTILINE)))
    except OSError:
        return 1


def balance(units, workers):
    """Heaviest unit first, each to the share that is lightest so far. units is a list of (name,
    weight), so a module named twice runs twice, as it does without -j."""
    shares = [[0.0, []] for _ in range(workers)]
    for name, weight in sorted(units, key=lambda unit: -unit[1]):
        lightest = min(shares, key=lambda share: share[0])
        lightest[0] += weight
        lightest[1].append(name)
    return [names for _, names in shares if names]


def split_heavy(names, weight, jobs: int) -> list:
    """Each run unit with its weight. A whole module heavier than an even share of the run would
    hold every other worker up, so it becomes parts k/m that split it by test class."""
    even = sum(weight[name] for name in names) / jobs
    units = []
    for name in names:
        parts = min(jobs, math.ceil(weight[name] / even)) if even and "." not in name else 1
        if parts > 1:
            units += [(f"{name}#{k}/{parts}", weight[name] / parts) for k in range(1, parts + 1)]
        else:
            units.append((name, weight[name]))
    return units


def held_inside(folder: Path, skip=None):
    """A tagrun lock or worker marker under folder that a live process holds, or None. A run
    that started beside this one, with its store inside folder, holds one of them."""
    fcntl = locking()
    if fcntl is None:
        return None
    for top, _, files in os.walk(folder):
        for name in files:
            path = Path(top, name)
            if (name != MARK and not name.endswith(".tagrun.lock")) or path == skip:
                continue
            try:
                handle = os.open(path, os.O_RDONLY)
            except OSError:
                continue
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return path
            finally:
                os.close(handle)
    return None


def remove_unless_used(folder: Path):
    """Delete folder unless a live process holds a tagrun lock or worker marker inside it, other
    than its own marker, and return that lock if one does. The folder is moved aside first, so a
    run that takes its lock inside it after the look finds its lock file gone and stops."""
    aside = folder.with_name(f"{folder.name}.gone-{uuid.uuid4().hex[:8]}")
    try:
        os.rename(folder, aside)
    except OSError:
        return folder
    used = held_inside(aside, skip=aside / MARK)
    if used is None:
        shutil.rmtree(aside, ignore_errors=True)
        return None
    try:
        os.rename(aside, folder)
    except OSError:
        return aside
    return folder / used.relative_to(aside)


def inside_worker_folder(store: Path):
    """The worker folder of another tagrun run that store lies in, or None. Its workers would
    reach this run's stores, and its cleanup would delete them."""
    for folder in store.resolve().parents:
        if re.fullmatch(r".+\.w\d+", folder.name) and (folder / MARK).is_file():
            return folder
    return None


def hold(store: Path):
    """Keep a second tagrun -j off the same TABSTOP_DB, whose workers would use the same folders
    and the same times file. Every worker inherits the lock, so it goes only when this process
    and all its workers have ended, however they end."""
    fcntl = locking()
    if fcntl is None:
        return None
    store.parent.mkdir(parents=True, exist_ok=True)
    handle = open(f"{store}.tagrun.lock", "a")  # noqa: SIM115 held open for the whole run
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(os.fstat(handle.fileno()), os.stat(handle.name)):
            raise OSError("the lock file was replaced while it was taken")
    except OSError:
        handle.close()
        raise SystemExit(
            f"tagrun: another tagrun -j, or a worker it started, is running with "
            f"TABSTOP_DB={store}, give each run its own"
        ) from None
    return handle


def read_times(path: Path, want: str) -> dict:
    try:
        known = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    found = known.get(want) if isinstance(known, dict) else None
    return found if isinstance(found, dict) else {}


def write_times(path: Path, want: str, seconds: dict) -> None:
    try:
        known = json.loads(path.read_text())
    except (OSError, ValueError):
        known = {}
    if not isinstance(known, dict):
        known = {}
    known[want] = {**read_times(path, want), **seconds}
    spare = path.with_name(path.name + ".new")
    spare.write_text(json.dumps(known, indent=1, sort_keys=True))
    spare.replace(path)


class Run:
    """What every worker of one run shares: the tag, -v, the caller's store and temp folder."""

    def __init__(self, want: str, verbose: bool, store: Path, lock=None):
        self.want, self.verbose, self.store, self.lock = want, verbose, store, lock
        self.id = f"tagrun run {uuid.uuid4().hex}"
        self.temp = Path(tempfile.gettempdir())
        self.totals = {"ran": 0, "failures": 0, "errors": 0, "kinds": collections.Counter()}
        self.details = []
        self.seconds, self.ok = {}, True

    def start(self, number: int, names, alone: bool):
        """Worker number: this script on names, with its own store folder and TMPDIR."""
        folder = Path(f"{self.store}.w{number}")
        mark = self.claim(folder)
        # a short name, as screens wrap at 80 columns
        tmpdir = self.temp / f"w{number}"
        shutil.rmtree(tmpdir, ignore_errors=True)
        tmpdir.mkdir(mode=0o700)
        report = folder / "report.json"
        env = {**os.environ, "TABSTOP_DB": str(folder / self.store.name), "TMPDIR": str(tmpdir)}
        extra = {}
        if os.name == "posix":
            # The worker inherits the run's lock and its folder's, and leads its own process
            # group, so tagrun can stop it and every process it started.
            env[LOCK_FD] = str(mark.fileno())
            held = [mark.fileno()] + ([self.lock.fileno()] if self.lock else [])
            extra = {"pass_fds": held, "start_new_session": True}
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            self.want,
            "--report",
            str(report),
        ]
        command += ["-v"] if self.verbose else []
        command += ["--alone"] if alone else []
        return subprocess.Popen([*command, *names], env=env, **extra), report, tmpdir, mark

    def claim(self, folder: Path):
        """Make folder this run's worker folder and return its marker, open and locked. A folder
        left by a crashed run, marked and with no worker holding its lock, is deleted first."""
        fcntl = locking()
        if folder.exists() or folder.is_symlink():
            old = folder / MARK
            if folder.is_symlink() or not folder.is_dir() or not old.is_file():
                raise SystemExit(
                    f"tagrun: {folder} exists and is not a tagrun worker folder, move it"
                )
            with open(old, "a") as handle:
                if fcntl:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        raise SystemExit(
                            f"tagrun: a worker of another tagrun run still uses {folder}, "
                            "wait for it to end or give this run another TABSTOP_DB"
                        ) from None
                used = remove_unless_used(folder)
                if used:
                    raise SystemExit(
                        f"tagrun: another tagrun run holds {used}, so {folder} stays, "
                        "give this run another TABSTOP_DB"
                    )
        folder.mkdir(parents=True)
        mark = open(folder / MARK, "w")  # noqa: SIM115 held open until the worker has ended
        mark.write(self.id)
        mark.flush()
        if fcntl:
            fcntl.flock(mark, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return mark

    def release(self, folder: Path, mark) -> None:
        """Delete folder only when its marker is still the one this run holds with its id, and no
        other run that started beside this one holds a lock inside it."""
        try:
            ours = os.path.samestat(os.fstat(mark.fileno()), os.stat(folder / MARK)) and (
                (folder / MARK).read_text() == self.id
            )
        except OSError:
            ours = False
        used = remove_unless_used(folder) if ours else None
        if used:
            print(f"tagrun: left {folder}, another tagrun run holds {used}", file=sys.stderr)
        mark.close()

    def collect(self, number: int, process, report: Path, names) -> None:
        """Add one finished worker's report. A worker that died or left no report counts as an
        error, so a lost share can never pass."""
        code = finish(process)
        try:
            found = json.loads(report.read_text())
        except (OSError, ValueError):
            found = None
        if found is None or code not in (0, 1):
            self.totals["errors"] += 1
            reason = f"exited with code {code} running {' '.join(names)}"
            self.totals["kinds"][(f"worker {number}", reason[:110])] += 1
            self.ok = False
        if found is None:
            return
        for key in ("ran", "failures", "errors"):
            self.totals[key] += found[key]
        self.details += found.get("details", [])
        for module, reason, count in found["kinds"]:
            self.totals["kinds"][(module, reason)] += count
        for module, spent in found["seconds"].items():
            self.seconds[module] = round(self.seconds.get(module, 0) + spent, 3)
        self.ok = self.ok and found["ok"] and code == 0

    def phase(self, shares, first: int, alone: bool = False) -> None:
        """Start one worker per share, numbered from first, and wait for them all."""
        running = []
        try:
            for offset, names in enumerate(shares):
                running.append((first + offset, names, *self.start(first + offset, names, alone)))
            for number, names, process, report, *_ in running:
                self.collect(number, process, report, names)
        finally:
            # A second signal must not cut the cleanup short. It is acted on once this is done.
            masked = getattr(signal, "pthread_sigmask", None)
            if masked:
                masked(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
            try:
                for _, _, process, report, tmpdir, mark in running:
                    if process.returncode is None:
                        kill_group(process)
                        process.wait()
                    shutil.rmtree(tmpdir, ignore_errors=True)
                    # The store folder goes too, so no test, such as the hygiene one reading
                    # untracked files when TABSTOP_DB is in the checkout, finds a worker's
                    # leftovers.
                    self.release(report.parent, mark)
            finally:
                if masked:
                    masked(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})


def kill_group(process) -> None:
    """Kill a worker that has not been reaped yet and every process left in its group. Its pid is
    not free while it is unreaped, so the group cannot be anyone else's."""
    if os.name != "posix":
        process.kill()
        return
    # macOS answers EPERM instead of ESRCH for a group whose only member has exited
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def finish(process) -> int:
    """Wait for a worker to end, kill what it left running in its group, then reap it."""
    if hasattr(os, "waitid"):
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        kill_group(process)
    return process.wait()


def parallel(argv, jobs: int) -> int:
    want = argv[0] if argv else "all"
    names = [a for a in argv[1:] if not a.startswith("-")] or sorted(
        path.stem for path in HERE.glob("test_*.py")
    )
    store = Path(os.environ["TABSTOP_DB"])  # clock.py always sets one
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, stop_on_signal)
    try:
        return run_parallel(want, names, jobs, store, "-v" in argv)
    except Stopped as stop:
        print(
            f"tagrun: stopped by {signal.Signals(stop.args[0]).name}, workers too", file=sys.stderr
        )
        return 128 + stop.args[0]


def run_parallel(want: str, names, jobs: int, store: Path, verbose: bool) -> int:
    # The lock comes first. A run whose worker folder this store is in moves that folder aside
    # before it looks for locks inside, so once this lock holds, either that run sees it or the
    # marker check below sees that run.
    lock = hold(store)
    outer = inside_worker_folder(store)
    if outer:
        raise SystemExit(
            f"tagrun: TABSTOP_DB={store} is inside {outer}, a worker folder of another tagrun "
            "run, give this run a store outside it"
        )
    run = Run(want, verbose, store, lock)
    times = run.store.with_name(run.store.name + ".times.json")
    known = read_times(times, want)
    weight = (
        known
        if all(name in known for name in names)
        else {name: count_tests(name) for name in names}
    )
    # Every module runs in both phases: the parallel one skips the tests of SERIAL classes and the
    # last one runs only those, so each test runs once and a SERIAL class never runs beside others.
    shares = balance(split_heavy(names, weight, jobs), jobs)
    began = time.monotonic()
    run.phase(shares, 1)
    run.phase([names], len(shares) + 1, alone=True)
    wall = time.monotonic() - began
    write_times(times, want, run.seconds)
    totals = run.totals
    print_details(run.details)
    summary(want, totals["ran"], totals["failures"], totals["errors"], totals["kinds"])
    print(f"wall {wall:.1f}s with {len(shares)} workers, then {len(SERIAL)} SERIAL entries alone")
    if lock:
        lock.close()
    return 0 if run.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
