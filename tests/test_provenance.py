"""provenance-safe diagnostics. The expected answers are written by hand, never taken from the
implementation's own authorization.
Every surface runs through the entry point of the implementation under test (READPATH_IMPL=legacy
runs the frozen package)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import inspect
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

import canary
import readlib
from readlib import Case, new, preserves
from test_hook_imports import CHILD, ROOT, Child  # constants only

SRC = ROOT / "src" / "tabstop"
NOTES = "Tabstop found a problem while reading"


def run_all(case, info, skip=()):
    return {
        name: canary.cli(case, *argv, stdin=stdin)
        for name, argv, stdin in canary.surfaces(case, info["refs"])
        if name not in skip
    }


def tty_previews(case, info):
    """Forget and erase previews of the AUTHORIZED message whose copy elsewhere has more notes, on a
    terminal."""
    ref = info["refs"]["ER"][0]
    return {
        f"{cmd}-er": canary.cli_tty(case, cmd, ref, answer="n\n") for cmd in ("forget", "erase")
    }


def in_process(case, info, mutate=None, tag="x"):
    """The prompt text of the OK session, with `mutate` (excluded writes) landing between the
    snapshot and the emit."""
    out = {}
    case.read()
    case.raw_event(
        "pend",
        f"pend-{tag}",
        info["dirs"]["ok"],
        "OK_pending authorized row",
        at="2026-11-01T10:30:00+00:00",
        how="typed",
        who="you",
        root=info["dirs"]["ok"],
    )
    if mutate:
        readlib.readctx().on_render = lambda stage: mutate() if stage == "rendered" else None
    out["prompt-text"] = case.changes(info["dirs"]["ok"], "mix-1")
    readlib.readctx().on_render = None
    return out


class Canary(Case):
    def built(self, **kw):
        return canary.build(self, **kw)


class Surfaces(Canary):
    @preserves
    def test_canary_has_a_row_for_every_authorization_clause(self):
        info = self.built()
        names = {"out": info["dirs"]["out"], "ign": info["dirs"]["ign"], "ok": info["dirs"]["ok"]}
        for clause, sql in canary.CLAUSES.items():
            self.assertTrue(
                self.db.execute(sql, names).fetchone(),
                f"no canary row is excluded by the {clause} clause alone: a mutation of that "
                "clause could not be detected",
            )

    def restore(self, seed_db, seed_root):
        """Put the seed back at the SAME store path and transcript root (no new filename, no new
        directory, same mtimes)."""
        self.db.close()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
        source, target = sqlite3.connect(seed_db), sqlite3.connect(self.db_path)
        source.backup(target)
        source.close()
        target.close()
        shutil.rmtree(self.root)
        shutil.copytree(seed_root, self.root)
        shutil.rmtree(Path(self.db_path).parent / "claims", ignore_errors=True)  # a store's state
        self.db = self.E.store_connection.connect(self.db_path)
        self.addCleanup(self.db.close)
        for (path,) in self.db.execute(
            "SELECT path FROM sources"
            # the filesystem may or may not hand a copied file its old inode back: record the
            # real one, so every run sees the same unchanged sources
        ).fetchall():
            if os.path.exists(path):
                self.db.execute(
                    "UPDATE sources SET inode = ? WHERE path = ?", (os.stat(path).st_ino, path)
                )
        self.E.projects.git_root.cache_clear()
        if hasattr(self, "clock"):  # the same clock order in both runs
            self.clock.now = 1000.0
            self.batches = []

    def environment(self):
        """Everything the authorized reader can see except the excluded rows: where it lives, the
        scope, the ignores, the delivery cursors, the ok folder's rows."""
        ok = self.dirs["ok"]
        return {
            "store": str(self.db_path),
            "root": str(self.root),
            "dirs": dict(self.dirs),
            "scope": sorted(self.E.store_scope.scope_folders(self.db)),
            "ignores": sorted(tuple(r) for r in self.db.execute("SELECT * FROM ignored")),
            "delivered": sorted(tuple(r) for r in self.db.execute("SELECT * FROM delivered")),
            "ok_events": sorted(
                tuple(r)
                for r in self.db.execute(
                    "SELECT ref, session, text, at FROM event_rows WHERE cwd = ? AND hidden = 0",
                    (ok,),
                )
            ),
            "ok_notes": sorted(
                tuple(r)
                for r in self.db.execute(
                    "SELECT n.ref, n.session, n.text, n.seq FROM note_rows n JOIN event_rows e "
                    "ON e.session = n.session AND e.ref = n.event_ref WHERE e.cwd = ? AND "
                    "e.hidden = 0",
                    (ok,),
                )
            ),
        }

    def paired(self, name, run):
        """ONE seed (the OK folder alone, identical delivery state) is built once, in one store path
        and one transcript root. Each run restores that
        seed to the same paths, goes through the identical scope/ignore sequence, and only the
        second adds the excluded rows. `run` sees both, and the
        authorized environments (paths, scope, ignores, cursors, sessions, clock) are asserted equal
        before each run."""
        self.fresh_store(name)
        self.dirs = None
        info = canary.build(self, kinds=("ok",))
        info["refs"].setdefault("CANARY", ["o00000000"])
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        seed_db, seed_root = self.dir / f"{name}-seed.db", self.dir / f"{name}-seed-root"
        target = sqlite3.connect(seed_db)
        self.db.backup(target)
        target.close()
        shutil.copytree(self.root, seed_root)
        results, environments = [], []
        for with_excluded in (False, True):
            self.restore(seed_db, seed_root)
            self.E.store_scope.add_scope(
                self.db,
                None,
                # the same widening, ignore and narrowing in both runs; only the rows between them
                # differ
            )
            if with_excluded:
                for kind in ("out", "ign"):
                    canary.add_rows(self, "CANARY", self.dirs[kind], kind)
                canary.extras_before(self, ok=False, out=True)
                self.read()
                canary.extras_after(self)
                canary.extra_rows(self, ("out", "ign"))
            else:
                self.read()
            self.ignore(self.dirs["ign"])
            if with_excluded:
                self.raw_event(
                    "ign-only",
                    "ign-only-1",
                    self.dirs["ign"],
                    "CANARY_ignored_only: hidden flag not yet flipped",
                    hidden=0,
                )
            self.scope_only(self.dirs["ok"])
            run_info = {"dirs": info["dirs"], "refs": {k: list(v) for k, v in info["refs"].items()}}
            if with_excluded:
                run_info["refs"]["CANARY"] = [
                    r[0] for r in self.sql("SELECT ref FROM note_rows WHERE text LIKE 'CANARY_%'")
                ] or ["o00000000"]
            environments.append(self.environment())
            results.append(run(run_info, with_excluded))
        self.assertEqual(
            environments[0],
            environments[1],
            "precondition: both runs see the identical authorized environment (store and root "
            "paths, folders, scope, ignores, cursors, ok rows)",
        )
        return results

    @new
    def test_preview_and_confirm_do_not_reveal_excluded(self):
        def run(info, with_excluded):
            ref = info["refs"]["ER"][0]
            out = tty_previews(self, info)
            out["forget-yes"] = canary.cli_tty(self, "forget", ref, answer="y\n")
            self.assertEqual(out["forget-yes"].code, 0, f"forget succeeded: {out['forget-yes']!r}")
            self.assertEqual(
                self.sql("SELECT count(*) FROM actions WHERE ref = ? AND action = 'forget'", ref)[
                    0
                ][0],
                1,
                "and its effect: one forget action",
            )
            out["unforget-yes"] = canary.cli_tty(self, "unforget", ref, answer="y\n")
            self.assertEqual(
                out["unforget-yes"].code, 0, f"unforget succeeded: {out['unforget-yes']!r}"
            )
            self.assertEqual(
                self.sql("SELECT count(*) FROM actions WHERE ref = ? AND action = 'unforget'", ref)[
                    0
                ][0],
                1,
                "and its effect: one unforget action",
            )
            if with_excluded:
                excluded = canary.cli_tty(self, "erase", self.ref("decided", "er-1", 1))
                unknown = canary.cli_tty(self, "erase", "o00000000000000")

                def swap(o, ref_):
                    return (
                        o.code,
                        o.out.replace(ref_.encode(), b"REF"),
                        o.err.replace(ref_.encode(), b"REF"),
                    )

                self.assertEqual(
                    swap(excluded, self.ref("decided", "er-1", 1)),
                    swap(unknown, "o00000000000000"),
                    "a ref whose source is excluded answers exactly as an unknown ref (status, "
                    "both streams)",
                )
            return out

        plain, mixed = self.paired("v7", run)
        self.assertEqual(
            {k: mixed[k] for k in mixed if mixed[k] != plain[k]},
            {},
            "previews and confirmations (counts, placeholders, exit status, streams) must not "
            "change with excluded rows",
        )
        self.assertNotIn("CANARY_", mixed["erase-er"])

    @new
    def test_erase_confirmation_does_not_reveal_excluded(self):
        def run(info, _with_excluded):
            result = canary.cli_tty(self, "erase", info["refs"]["ER"][0], answer="y\n")
            self.assertEqual(result.code, 0, f"the erase succeeded: {result!r}")
            self.assertRegex(result.out.decode(errors="replace"), r"(?i)erased", "and says so")
            self.assertEqual(
                {r[0] for r in self.sql("SELECT text FROM event_rows WHERE session = 'er-ok'")},
                {""},
                "the erase effect: the message text is gone",
            )
            self.assertEqual(
                {r[0] for r in self.sql("SELECT text FROM note_rows WHERE session = 'er-ok'")},
                {""},
                "and its notes",
            )
            return result

        plain, mixed = self.paired("v7e", run)
        self.assertEqual(
            mixed,
            plain,
            "the successful erase's complete output (status, streams) is the same with and "
            "without excluded rows",
        )
        self.assertNotIn("CANARY_", mixed)

    @new
    def test_canary_never_on_any_surface(self):
        info = self.built()
        outputs = {**run_all(self, info), **tty_previews(self, info)}

        def raw(out):  # a search echoes the typed query in quotes, which is not stored content
            data = out.all if isinstance(out, canary.Out) else out.encode()
            return data.replace(b'"CANARY_typed"', b'"query"')

        leaks = {
            name: sorted(set(re.findall(rb"CANARY_\w*", raw(out))))[:3]
            for name, out in outputs.items()
            if b"CANARY_" in raw(out)
        }
        leaks.update(
            {
                k: v
                for k, v in (
                    (n, re.findall(r"CANARY_\w*", t)[:3])
                    for n, t in in_process(self, info, tag="v1").items()
                )
                if v
            }
        )
        self.assertEqual(leaks, {}, "excluded provenance reached these surfaces")
        for name, text in canary.MUST_SHOW.items():
            self.assertIn(text, outputs[name], f"{name} must keep its OK twin")

    @new
    def test_output_bytes_independent_of_excluded_rows(self):
        def run(info, with_excluded):
            skip = [
                n
                for n, *_ in canary.surfaces(self, info["refs"])
                if n.endswith(("-out", "-ign", "-excluded"))
            ]
            out = {**run_all(self, info, skip), **tty_previews(self, info)}
            out["prompt"] = self.changes(self.dirs["ok"], "mix-1")

            def excluded_mutations():
                other = self.other()
                other.execute("UPDATE event_rows SET hidden = 1 WHERE session LIKE 'canary-%'")
                other.execute(
                    "INSERT INTO actions (ref, at, action) VALUES (?, "
                    "'2026-11-01T11:00:00+00:00', 'forget')",
                    (info["refs"]["CANARY"][0],),
                )

            out.update(
                {
                    f"inproc-{k}": v
                    for k, v in in_process(
                        self, info, mutate=excluded_mutations if with_excluded else None, tag="same"
                    ).items()
                }
            )
            return out

        plain, mixed = self.paired("v5", run)
        self.assertIn(b"OK_open", plain["status-all"].all, "precondition: the OK twin prints")
        self.assertEqual(
            {k: v for k, v in mixed.items() if v != plain[k]},
            {},
            "complete output (streams, status and the prompt text) changed when excluded rows "
            "were added",
        )


class Hooks(Canary):
    def child(self, command, boom):
        pkg = self.E.package
        part = "prompt" if command == "prompt" else "session"
        setup = (
            f"sys.path.insert(0, {str(ROOT / 'tests' / 'legacy')!r})\nimport {pkg}.hooks.{part} "
            "as c\n"
            "def boom(*a, **k): raise RuntimeError('CANARY_exc /secret/path')\n"
            + boom.replace("c.", "c.", 1)
        )
        return child_run(self, command, setup)

    @new
    def test_hook_hard_failure_prints_fixed_sentence_only(self):
        for command, patch in (
            ("prompt", "c.prompt_context = boom"),
            ("hook", "c.session_context = boom"),
        ):
            out, err, info = self.child(command, patch)
            self.assertNotIn("CANARY_exc", out + err, f"{command}: exception text printed ")
            self.assertNotIn("/secret/path", out + err, command)
            self.assertEqual(info["code"], 0)
            self.assertEqual(
                len(json.loads(out)["hookSpecificOutput"]["additionalContext"].splitlines()),
                1,
                f"{command}: exactly one fixed sentence",
            )
        out, err, info = self.child("stop", "c.read_own = boom")
        self.assertEqual((out, info["code"]), ("", 0), "stop prints nothing")
        self.assertNotIn("CANARY_exc", err)

    @new
    def test_exception_text_never_formatted(self):
        offenders = []
        for path in [
            *(SRC / "hooks").glob("*.py"),
            *(SRC / "render").glob("*.py"),
            *(SRC / "cli").rglob("*.py"),
        ]:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ExceptHandler) and node.name:
                    for inner in ast.walk(node):
                        if (
                            isinstance(inner, ast.Name)
                            and inner.id == node.name
                            and isinstance(inner.ctx, ast.Load)
                        ):
                            offenders.append(f"{path.relative_to(ROOT)}:{inner.lineno}")
        self.assertEqual(
            offenders,
            [],
            "an exception value is read in an except block of an output-reaching module",
        )


class Diagnostics(Canary):
    def spanning_session(self, with_excluded):
        self.dirs = canary.folders(self)
        canary.add_rows(self, "OK", self.dirs["ok"], "ok")
        mix = self.session("mix-1", self.dirs["ok"])
        mix.typed("OK_mix typed")
        if with_excluded:
            self.session(
                "mix-1",
                self.dirs["out"],
                at=readlib.START + __import__("datetime").timedelta(hours=1),
            ).typed("CANARY_excluded line of the same session")
        self.read()
        self.E.store_ingest.record_problem(
            self.db,
            "mix-1",
            "bad-line",
            "RAW_DETAIL of a failing read",
            "2026-11-01T10:05:00+00:00",
            "",
        )
        self.scope_only(self.dirs["ok"])
        return "\n".join(self.E.render_delta.source_problem_lines(self.db, ("mix-1",), -1, 10**6))

    @new
    def test_source_problem_provenance_only(self):
        allowed = self.spanning_session(False)
        self.assertTrue(
            allowed.startswith(NOTES),
            "a provenance-bearing problem whose recorded folders are all allowed prints its "
            "fixed template",
        )
        self.assertNotIn(
            "RAW_DETAIL",
            allowed,
            "diagnostics are fixed templates built from enumerated fields, not stored text",
        )
        before = allowed
        self.raw_event(
            "mix-1",
            "late-excl",
            self.dirs["out"],
            "CANARY_later",
            how="typed",
            who="you",
            root=self.dirs["out"],
        )
        self.assertEqual(
            "\n".join(self.E.render_delta.source_problem_lines(self.db, ("mix-1",), -1, 10**6)),
            before,
            "an excluded event added later to the session changes nothing",
        )
        self.fresh_store("v3b")
        suppressed = self.spanning_session(True)
        self.assertEqual(
            suppressed, "", "a problem whose recorded folders include an excluded one is suppressed"
        )

    @preserves
    def test_ignored_hook_folder_prints_no_diagnostics(
        self,
    ):  # the gate already wins ; kept as a regression gate for the reordering makes
        self.dirs = canary.folders(self)
        canary.add_rows(self, "CANARY", self.dirs["ign"], "ign")
        self.read()
        self.E.store_ingest.record_problem(
            self.db, "canary-ign", "bad-line", "CANARY_detail", "2026-11-01T10:05:00+00:00", ""
        )
        self.ignore(self.dirs["ign"])
        self.scope_only(self.dirs["ok"] if "ok" in self.dirs else self.dirs["out"])
        out = canary.cli(self, "prompt", cwd=self.dirs["out"], stdin=canary.hook_stdin(self, "ign"))
        sess = canary.cli(self, "hook", cwd=self.dirs["out"], stdin=canary.hook_stdin(self, "ign"))
        self.assertEqual(
            (out.out, sess.out),
            (b"", b""),
            "an ignored hook folder prints nothing at all, diagnostics included",
        )

    @new
    def test_stored_findings_provenance(self):
        self.dirs = canary.folders(self)
        canary.build(self)
        self.project(self.dirs["ok"])
        findings = [(f.kind, f.detail) for f in self.view().findings]
        self.assertFalse(
            [f for f in findings if f[0] == "changed-text"],
            "a copy with excluded provenance can neither create the changed-text finding nor "
            "change its count ",
        )
        self.assertFalse(
            [f for f in findings if "CANARY" in f[1] or "noprov" in f[1]],
            "legacy rows without provenance (prov = 0) never print",
        )
        self.assertFalse(
            [f for f in findings if f[0] == "lost-event"], "a lost-event finding never prints"
        )

    @new
    def test_problem_provenance_persisted(self):
        self.dirs = canary.folders(self)
        canary.add_rows(self, "OK", self.dirs["ok"], "ok")
        self.read()
        self.E.store_ingest.record_problem(
            self.db, "ok-ok", "bad-line", "detail", "2026-11-01T10:05:00+00:00", ""
        )
        row = self.db.execute("SELECT * FROM problems ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["prov"], 1)
        self.assertTrue(row["src_path"])
        self.assertGreaterEqual(self.sql("SELECT count(*) FROM problem_folders")[0][0], 1)

    @new
    def test_auxiliary_selectors_independent_of_excluded_rows(self):
        self.dirs = canary.folders(self)
        canary.add_rows(self, "OK", self.dirs["ok"], "ok")
        self.read()
        sdir = "/work/scriptonly"
        project = self.raw_event(
            "sc", "sp1", sdir, "launchword prompt", how="script", who="you", root=sdir
        )
        self.scope_only(self.dirs["ok"], sdir)

        def found():
            return [
                (r["ref"], r["session"]) for r in self.E.store_search.search(self.db, "launchword")
            ]

        def scripted():
            return sorted(self.E.store_refs.script_projects(self.db))

        def rendered():
            return {
                n: canary.cli(self, *a)
                for n, a in (
                    ("search", ["search", "launchword"]),
                    ("search-json", ["search", "--json", "--rich", "launchword"]),
                    ("search-scripts", ["search", "launchword", "--scripts"]),
                    ("overview", []),
                    ("status-all", ["status", "--all"]),
                )
            }

        before_rendered = rendered()
        before = (found(), scripted())
        self.assertEqual(
            before[0], [], "precondition: an allowed script prompt is excluded from ordinary search"
        )
        self.assertIn(
            project, before[1], "precondition: a script-only project is classified as scripted"
        )
        self.raw_event(
            "sc",
            "tp1",
            self.dirs["out"],
            "CANARY_typed elsewhere",
            how="typed",
            who="you",
            root=self.dirs["out"],
        )
        self.raw_event(
            "scx", "tp2", self.dirs["out"], "CANARY_typed again", how="typed", who="you", root=sdir
        )  # an excluded typed line carrying project P
        self.assertEqual(
            (found(), scripted()), before, "classification counts allowed, unhidden events only"
        )
        after_rendered = rendered()
        self.assertEqual(
            {k: v for k, v in after_rendered.items() if v != before_rendered[k]},
            {},
            "complete rendered search and overview are byte-identical with and without the "
            "excluded rows",
        )

    @new
    def test_selector_queries_join_the_allowed_set_and_filter_hidden(self):
        E = self.E
        selectors = {
            "db.script_sessions": E.store_refs.script_sessions,
            "db.script_projects": E.store_refs.script_projects,
            "db.search": E.store_search.search,
            "db.search_partial": E.store_search.search_partial,
            "render.authorized_window": E.render_messages.authorized_window,
            "render.source_problem_lines": E.render_delta.source_problem_lines,
            "view.stored_findings": E.core_viewfindings.stored_findings,
        }
        helpers = {
            "view.stored_findings": (
                E.core_viewfindings._event_problems,
                E.core_viewfindings._source_problems,
                E.core_viewfindings._changed_refs,
            )
        }
        for name, fn in selectors.items():
            source = "".join(inspect.getsource(part) for part in (fn, *helpers.get(name, ())))
            self.assertTrue(
                "allowed_folders" in source or "allowed_init" in source,
                f"{name} joins the allowed folders",
            )
            self.assertTrue(
                re.search(r"hidden\s*=\s*0", source)
                or re.search(
                    r"\bFROM\s+(events|notes)\b", source
                ),  # the views events / notes embed hidden = 0
                f"{name} filters hidden rows (either alone fails)",
            )


def child_run(case, command, setup):
    db = case.dir / "hook.db"
    case.E.store_connection.connect(db).close()
    stdin = json.dumps(
        {
            "cwd": str(case.dir),
            "session_id": "none",
            "transcript_path": str(case.dir / "none.jsonl"),
        }
    )
    code = CHILD % {
        "command": command,
        "stdin": stdin,
        "setup": "sys.path.insert(0, {!r})\n".format(str(ROOT / "src")) + setup,
        "script": canary.launcher(case),
        "hook_modules": Child.hook_modules(case),
    }
    environ = {
        **os.environ,
        "TABSTOP_DB": str(db),
        "TABSTOP_TRANSCRIPTS": str(case.root),
        "TABSTOP_READER": "off",
        "HOME": str(case.dir),
    }
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=environ, timeout=60
    )
    stderr, _, tail = done.stderr.rpartition("\n@@")
    return done.stdout, stderr, (json.loads(tail) if tail else {"code": done.returncode})


if __name__ == "__main__":
    unittest.main()
