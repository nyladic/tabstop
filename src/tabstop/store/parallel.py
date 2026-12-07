"""Read many transcripts at once in worker processes, for a read big enough to wait on.

The files are the ones read_all already admitted. Each worker opens its own connection and runs the
same per-file reader the serial loop runs, so every scope check, cursor and batch is the one a
serial read makes. SQLite takes the workers' short batch transactions one at a time.
"""

import os
import sqlite3
import time
from pathlib import Path

from .paths import is_rollout, is_subagent_file

PARALLEL_FROM = 64 * 1024 * 1024  # below this a read is over before workers would start
MOST_WORKERS = 8
END_WAIT_SECONDS = 5.0  # the longest the last progress of a finished job is waited for

_worker: dict = {}  # in a worker process: the queue its progress goes back on


def workers() -> int:
    """How many processes a big read uses: one per core this process may run on, within reason."""
    count = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    return min(count, MOST_WORKERS)


def phases(todo: list[Path], left: dict) -> list[list[tuple]]:
    """The jobs of a read in the serial loop's order: main transcripts, then subagent files. A main
    transcript's notes and its runs are two jobs, as each pass keeps its own cursor and tables, so
    the longest transcript is never read twice in a row. Biggest first, so none starts last."""
    mains, subagents = [], []
    for path in todo:
        _, notes, runs = left[path]
        if is_subagent_file(path):
            subagents.append((notes, "notes", path))
        else:
            mains.append((notes, "notes", path))
            if runs is not None and not is_rollout(path):
                mains.append((runs, "runs", path))
    jobs = [sorted(found, key=lambda job: -job[0]) for found in (mains, subagents)]
    return [[(kind, path, share) for share, kind, path in found] for found in jobs if found]


def read(
    db: sqlite3.Connection, todo: list[Path], left: dict, now, tally, gentle: bool = False
) -> bool:
    """Read the files with a pool of workers. False when the workers could not start or one of them
    died: nothing is lost, since every batch commits alone, and the caller reads what is left."""
    import multiprocessing
    from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
    from concurrent.futures.process import BrokenProcessPool

    store = db.execute("PRAGMA database_list").fetchone()["file"]
    try:
        context = multiprocessing.get_context("spawn")  # the same on every system
        sent = context.Queue()
        pool = ProcessPoolExecutor(
            min(workers(), len(todo)), context, initializer=_start, initargs=(sent, store, gentle)
        )
    except (OSError, ImportError, ValueError):
        return False
    shown = tally
    tally = _Capped(shown)  # every progress report goes through here, so none passes the total
    try:
        ended = finished = owed = 0
        first = tally.done
        for jobs in phases(todo, left):  # a phase ends before the next one starts
            running = {pool.submit(_read_one, (*job, now)) for job in jobs}
            while running:
                done, running = wait(running, timeout=0.1, return_when=FIRST_COMPLETED)
                ended += _drain(sent, tally)
                for job in done:
                    # a worker's error is raised here, as the serial loop raises it
                    owed += job.result()
                finished += len(done)
        _drain(sent, tally, finished - ended)  # each job's last message, still on its way
        owed = min(owed, shown.total - first)  # a file that grew since the total was set adds none
        if shown.done < first + owed:  # the wait ran out: the jobs' own counts say what is missing
            tally.moved_by(first + owed - shown.done)
        tally.close()  # whatever still arrives is already counted
    except BrokenProcessPool:
        return False
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        _drain(sent, tally)
    return True


class _Capped:
    """Passes progress on to the read's tally, never past its total, and drops what arrives after
    close: the read is then settled and any late message is already counted."""

    def __init__(self, tally):
        self.tally, self.open = tally, True

    @property
    def done(self) -> int:
        return self.tally.done

    def close(self) -> None:
        self.open = False

    def moved_by(self, count: int) -> None:
        count = min(count, self.tally.total - self.tally.done)
        if self.open and count > 0:
            self.tally.moved_by(count)


def _drain(sent, tally, owed: int = 0) -> int:
    """Count what the workers have told so far, and the jobs that said they ended. A worker's queue
    is flushed by a thread of its own, after the job's result is back, so `owed` is how many more
    ends to wait for (a few seconds at most): a job's end comes after all its progress."""
    import queue

    ends, give_up = 0, time.monotonic() + END_WAIT_SECONDS  # one deadline, whatever arrives
    while time.monotonic() < give_up:
        try:
            told = sent.get(timeout=0.05) if ends < owed else sent.get_nowait()
        except queue.Empty:
            if ends < owed:
                continue
            return ends
        if told is None:
            ends += 1
        else:
            tally.moved_by(told)
    return ends


def _start(sent, store: str, gentle: bool) -> None:
    """Set a worker up for the whole read: its progress queue, its connection, and one read's worth
    of remembered answers, as the serial loop keeps for all its files."""
    from tabstop.core.projects import one_read
    from tabstop.store import connection

    if gentle and hasattr(os, "nice"):
        os.nice(10)  # a background read gives way to whatever the person is doing
    _use_queue(sent)
    _worker["db"] = connection.connect(Path(store))
    _worker["read"] = one_read()
    _worker["read"].__enter__()  # left open: the worker process ends with the read


def _use_queue(sent) -> None:
    """Send a worker's progress on `sent`. The worker never waits at exit for what it put to be
    taken: once the read has stopped listening, a full pipe would hold the worker, and the whole
    process with it, at exit. A message lost that way is one nobody wants any more."""
    sent.cancel_join_thread()
    _worker["sent"] = sent


def _read_one(job: tuple) -> int:
    """One pass over one file, as the serial loop makes it. How many bytes it moved, never more
    than `share`, the bytes the total counted for this job: a file that grew since adds none, so no
    job can report another job's bytes."""
    from tabstop.store import runpass
    from tabstop.store.reader import agent_start, read_file, unread_bytes

    kind, path, share, now = job
    db = _worker["db"]
    start, notes, runs = unread_bytes(db, path)
    if kind == "notes":
        report = Moved(start, min(notes, share))
        read_file(db, path, now, on_batch=report)
    else:
        assert runs is not None  # `unread_bytes` leaves it out only when asked not to count it
        report = Moved(agent_start(db, path), min(runs, share))
        runpass.read_runs(db, path, report)
    report.finish()
    _worker["sent"].put(None)  # after every message of this job, as one worker's queue keeps order
    return report.limit


class Moved:
    """Tell the coordinator how many more bytes of one cursor's share were read."""

    def __init__(self, start: int, limit: int):
        self.start, self.limit, self.told = start, limit, 0

    def __call__(self, at: int) -> None:
        self.tell(min(max(at - self.start, 0), self.limit))

    def finish(self) -> None:
        self.tell(self.limit)

    def tell(self, done: int) -> None:
        if done > self.told and "sent" in _worker:
            _worker["sent"].put(done - self.told)
            self.told = done
