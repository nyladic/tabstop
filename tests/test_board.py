"""Gate and board acceptance, using real loopback requests and synthetic local data."""

import http.client
import json
import re
import select
import signal
import socket
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import clock  # noqa: F401
from tabstop.store import addnote, connection, gates, scope
from test_cli import ROOT
from test_output import Screen

GATES = [
    "contract",
    "red",
    "green",
    "review",
    "risk",
    "localci",
    "stanch",
    "ci",
    "merged",
    "released",
]
SHA = "a" * 40
FIXTURES = Path(__file__).parent / "fixtures" / "board"


class BoardTest(Screen):
    seeded = False

    def setUp(self):
        super().setUp()
        self.shop = self.repo("shop", commits=1)
        self.db = connection.connect(self.db_path)
        self.addCleanup(self.db.close)
        scope.remove_scope(self.db, None)
        scope.add_scope(self.db, str(self.shop))

    def gate(self, gate="green", state="pass", sha=SHA, branch="feature", project="shop", *extra):
        return self.run_tabstop("gate", project, branch, gate, state, "--sha", sha, *extra)

    def recorded(self, **kwargs):
        done = self.gate(**kwargs)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def data(self, *extra):
        done = self.run_tabstop("board", "--json", *extra)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def start(self, no_network=False):
        command = [sys.executable, str(ROOT / "tabstop.py"), "board", "--port", "0"]
        if no_network:
            code = (
                "import socket,runpy,sys; "
                "from unittest.mock import patch; "
                "sys.argv=" + repr(command[1:]) + "; "
                'patch("socket.socket.connect",side_effect=AssertionError("outbound")).start(); '
                'patch("socket.getaddrinfo",side_effect=AssertionError("DNS")).start(); '
                'patch("socket.gethostbyaddr",side_effect=AssertionError("DNS")).start(); '
                'runpy.run_path(sys.argv[0],run_name="__main__")'
            )
            command = [sys.executable, "-u", "-c", code]
        else:
            command.insert(1, "-u")
        process = subprocess.Popen(
            command,
            env=self.env,
            cwd=self.dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self.stop, process)
        self.assertTrue(select.select([process.stdout], [], [], 10)[0], "board did not start")
        line = process.stdout.readline().strip()
        match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/\?t=([A-Za-z0-9_-]{43,})", line)
        self.assertIsNotNone(
            match, line + (process.stderr.read() if process.poll() is not None else "")
        )
        return process, int(match[1]), "/?t=" + match[2]

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()

    def get(self, port, path, host=None, method="GET"):
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.addCleanup(client.close)
        client.request(method, path, headers={"Host": host or f"127.0.0.1:{port}"})
        response = client.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode()

    def test_gate_records_and_board_shows_newest_per_gate(self):
        self.recorded(state="fail")
        self.recorded()
        change = self.data()["changes"][0]
        self.assertEqual([g["gate"] for g in change["gates"]], GATES)
        self.assertEqual(change["gates"][2]["state"], "pass")
        self.assertEqual(change["gates"][2]["id"], 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 2)

    def test_gate_refuses_unknown_gate_state_and_project(self):
        for kwargs, words in (
            ({"gate": "oops"}, GATES),
            ({"state": "oops"}, ["waiting", "running", "pass", "fail", "skipped"]),
            ({"project": "missing"}, ["tabstop"]),
        ):
            with self.subTest(kwargs=kwargs):
                done = self.gate(**kwargs)
                self.assertEqual(done.returncode, 2)
                self.assertEqual(done.stdout, "")
                for word in words:
                    self.assertIn(word, done.stderr)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 0)

    def test_gate_requires_sha_and_risk_refuses_skipped(self):
        for args in (
            ("gate", "shop", "feature", "green", "pass"),
            ("gate", "shop", "feature", "green", "pass", "--sha", ""),
            ("gate", "shop", "feature", "risk", "skipped", "--sha", SHA),
        ):
            self.assertEqual(self.run_tabstop(*args).returncode, 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 0)

    def test_board_page_escapes_and_has_csp(self):
        done = self.run_tabstop(
            "gate",
            "shop",
            "<branch>",
            "green",
            "pass",
            "--sha",
            SHA,
            "--note",
            '<script>alert("x")</script>',
            "--link",
            "https://example.com/?a=1&b=2",
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        _, port, path = self.start()
        status, headers, body = self.get(port, path)
        self.assertEqual(status, 200)
        self.assertNotIn("<script>", body)
        self.assertIn("&lt;script&gt;", body)
        self.assertIn("&lt;branch&gt;", body)
        self.assertIn("a=1&amp;b=2", body)
        self.assertIn('content="5"', body)
        self.assertEqual(
            headers["Content-Security-Policy"],
            "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_board_refuses_foreign_host_header(self):
        self.recorded()
        _, port, path = self.start()
        for host in (
            "evil.example",
            f"127.0.0.1:{port}.evil",
            "localhost",
            f"localhost:{port}@evil",
        ):
            status, _, body = self.get(port, path, host)
            self.assertEqual(status, 403)
            self.assertNotIn("feature", body)
        self.assertEqual(self.get(port, path, f"localhost:{port}")[0], 200)

    def test_board_requires_token_and_logs_nothing(self):
        self.recorded()
        process, port, path = self.start()
        for wrong in ("/", "/?t=wrong", path + "&t=wrong"):
            status, _, body = self.get(port, wrong)
            self.assertEqual(status, 403)
            self.assertNotIn("feature", body)
        self.assertEqual(self.get(port, path)[0], 200)
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=5)
        self.assertEqual((out, err, process.returncode), ("", "", 0))

    def test_board_binds_loopback_only(self):
        from tabstop.cli.commands.board import make_server

        with make_server(0, "token", lambda: {"board": 1, "gates": GATES, "changes": []}) as server:
            self.assertEqual(server.server_address[0], "127.0.0.1")

    def test_board_get_root_only(self):
        _, port, path = self.start()
        self.assertEqual(self.get(port, path.replace("/?", "/other?"))[0], 404)
        self.assertEqual(self.get(port, path, method="POST")[0], 405)

    def test_board_json_matches_page_data(self):
        self.recorded()
        model = self.data()
        _, port, path = self.start()
        body = self.get(port, path)[2]
        for change in model["changes"]:
            for value in (change["project"], change["branch"], change["sha"]):
                self.assertIn(value, body)
            for gate in change["gates"]:
                self.assertIn(gate["gate"], body)
                self.assertIn(gate["state"] or "not recorded", body)

    def test_merged_changes_hide_after_7_days_unless_all(self):
        self.recorded(gate="merged")
        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        self.db.execute("UPDATE gate_events SET at = ?", (old,))
        self.assertEqual(self.data()["changes"], [])
        self.assertEqual(len(self.data("--all")["changes"]), 1)

    def test_new_revision_after_old_merge(self):
        self.recorded(gate="merged")
        self.db.execute(
            "UPDATE gate_events SET at = ?",
            ((datetime.now(timezone.utc) - timedelta(days=8)).isoformat(),),
        )
        self.recorded(state="running", sha="b" * 40)
        change = self.data()["changes"][0]
        self.assertEqual(change["sha"], "b" * 40)
        self.assertEqual(change["gates"][8]["state"], None)
        self.assertEqual(change["gates"][2]["state"], "running")

    def test_newest_event_sha_is_current_and_other_sha_is_a_note(self):
        self.recorded(gate="review", sha=SHA)
        self.recorded(gate="green", sha="b" * 40, state="running")
        self.recorded(gate="ci", sha=SHA)
        change = self.data()["changes"][0]
        self.assertEqual(change["sha"], SHA)
        states = {g["gate"]: g["state"] for g in change["gates"]}
        self.assertEqual((states["green"], states["review"], states["ci"]), (None, "pass", "pass"))
        self.assertEqual(change["late"][0]["sha"], "b" * 40)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 3)

    def test_old_sha_event_before_current_started_is_not_a_note(self):
        self.recorded(gate="review", sha=SHA)
        self.recorded(gate="green", sha="b" * 40, state="running")
        change = self.data()["changes"][0]
        self.assertEqual(change["sha"], "b" * 40)
        self.assertEqual(change["late"], [])

    def test_rollback_makes_the_older_sha_current_with_its_fail(self):
        self.recorded(gate="green", sha=SHA, state="fail")
        self.recorded(gate="green", sha="b" * 40, state="pass")
        self.recorded(gate="green", sha=SHA, state="fail")
        change = self.data()["changes"][0]
        self.assertEqual(change["sha"], SHA)
        self.assertEqual(change["gates"][2]["state"], "fail")
        self.assertEqual(change["gates"][2]["id"], 3)
        self.assertEqual([item["sha"] for item in change["late"]], ["b" * 40])

    def test_late_result_for_older_sha_is_a_note_not_a_current_pass(self):
        self.recorded(gate="green", sha=SHA, state="pass")
        self.recorded(gate="green", sha="b" * 40, state="running")
        self.recorded(gate="review", sha=SHA, state="pass")
        change = self.data()["changes"][0]
        self.assertEqual(change["sha"], SHA)
        self.assertEqual(change["gates"][3]["state"], "pass")
        self.assertEqual(
            change["late"], [{"sha": "b" * 40, "gate": "green", "state": "running", "id": 2}]
        )

    def test_late_note_appears_on_the_page(self):
        self.recorded(gate="review", sha=SHA)
        self.recorded(gate="green", sha="b" * 40, state="running")
        self.recorded(gate="ci", sha=SHA, state="fail")
        _, port, path = self.start()
        body = self.get(port, path)[2]
        self.assertIn("Later result for another revision", body)
        self.assertIn("b" * 40, body)

    def test_idle_connection_does_not_freeze_the_board(self):
        self.recorded()
        _, port, path = self.start()
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            self.addCleanup(client.close)
            try:
                client.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
                status = client.getresponse().status
            except OSError:
                status = None
        self.assertEqual(status, 200)

    def test_gate_never_repoints_a_folder_or_writes_an_empty_root(self):
        self.recorded()
        before = self.db.execute("SELECT path, project FROM project_paths").fetchall()
        now = datetime.now(timezone.utc)
        root = before[0][0]
        gates.record(self.db, "other", root, "b", "green", "pass", SHA, "", "", now)
        gates.record(self.db, "shop", "", "b", "green", "pass", SHA, "", "", now)
        after = self.db.execute("SELECT path, project FROM project_paths").fetchall()
        self.assertEqual(sorted(map(tuple, after)), sorted(map(tuple, before)))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 3)

    def test_event_id_wins_timestamp_ties_and_clock_reversal(self):
        self.recorded(state="fail")
        self.recorded()
        self.db.execute("UPDATE gate_events SET at = '2000-01-01T00:00:00+00:00' WHERE id = 2")
        self.assertEqual(self.data()["changes"][0]["gates"][2]["state"], "pass")

    def test_secrets_paths_and_exact_identity(self):
        secret = "ghp_" + "A" * 36
        branch = "feature/" + secret
        done = self.run_tabstop(
            "gate",
            "shop",
            branch,
            "green",
            "pass",
            "--sha",
            SHA,
            "--note",
            "Use " + secret + " at /home/user/file",
            "--link",
            "https://example.com/?token=" + secret,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        row = self.db.execute("SELECT * FROM gate_events").fetchone()
        self.assertEqual(row["branch"], branch)
        self.assertNotIn(secret, row["note"])
        self.assertEqual(row["link"], "")
        self.assertIn("link", done.stdout.lower())
        data = self.data()
        self.assertNotIn(secret, json.dumps(data))
        self.assertNotIn("/home/user/file", json.dumps(data))
        self.assertIn("[redacted]", data["changes"][0]["branch"])
        _, port, path = self.start()
        body = self.get(port, path)[2]
        self.assertNotIn(secret, body)
        self.assertIn("[redacted]", body)

    def test_unsafe_links_dropped(self):
        for link in (
            "http://example.com",
            "javascript:alert(1)",
            "https://",
            "https://user:pass@example.com",
        ):
            done = self.run_tabstop(
                "gate", "shop", "feature", "green", "pass", "--sha", SHA, "--link", link
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("link", done.stdout.lower())
            self.assertIsNone(self.data()["changes"][0]["gates"][2]["link"])

    def test_gate_refuses_ambiguous_ignored_and_out_of_scope(self):
        self.recorded()
        other = self.repo("other", commits=1)
        twin = other / "shop"
        twin.mkdir()
        subprocess.run(["git", "-C", str(twin), "init", "-q", "-b", "main"], check=True)
        scope.add_scope(self.db, str(twin))
        refused = self.gate()
        self.assertEqual(refused.returncode, 2)
        self.assertNotIn("--project", refused.stderr)
        scope.remove_scope(self.db, str(twin))
        scope.ignore(self.db, str(self.shop))
        self.assertEqual(self.gate().returncode, 2)
        self.db.execute("DELETE FROM ignored")
        scope.remove_scope(self.db, str(self.shop))
        self.assertEqual(self.gate().returncode, 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 1)

    def test_privacy_changes_during_render(self):
        from tabstop.cli.commands.board import snapshot
        from tabstop.core import readctx
        from tabstop.store import actions

        self.recorded()
        other = connection.connect(self.db_path)
        self.addCleanup(other.close)
        for action in ("forget", "erase", "ignore", "uninstall"):
            with self.subTest(action=action):
                self.db.execute("DELETE FROM ignored")
                scope.add_scope(self.db, str(self.shop))
                note = addnote.record(
                    self.db,
                    str(self.shop),
                    "now",
                    "Private status",
                    "you",
                    datetime.now(timezone.utc),
                )
                fired = []

                def revoke(_stage, fired=fired, action=action, note=note):
                    if fired:
                        return
                    fired.append(True)
                    if action in ("forget", "erase"):
                        getattr(actions, action)(other, note)
                    elif action == "ignore":
                        scope.ignore(other, str(self.shop))
                    else:
                        scope.remove_scope(other, str(self.shop))

                with mock.patch.object(readctx, "on_render", revoke):
                    model = snapshot(self.db_path, False)
                self.assertTrue(fired)
                self.assertNotIn("Private status", json.dumps(model))
                if action in ("ignore", "uninstall"):
                    self.assertEqual(model["changes"], [])

    def test_live_gate_and_now_note_refresh(self):
        self.recorded()
        _, port, path = self.start()
        self.assertNotIn("Changed work", self.get(port, path)[2])
        done = self.run_tabstop("add", "Changed work", "--project", "shop")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.recorded(state="fail")
        body = self.get(port, path)[2]
        self.assertIn("Changed work", body)
        self.assertIn("fail", body)
        scope.ignore(self.db, str(self.shop))
        self.assertNotIn("Changed work", self.get(port, path)[2])
        self.assertEqual(self.data()["changes"], [])

    def test_privacy_actions_on_next_http_refresh(self):
        from tabstop.store import actions

        self.recorded()
        _, port, path = self.start()
        for action in ("forget", "erase", "ignore", "uninstall"):
            with self.subTest(action=action):
                self.db.execute("DELETE FROM ignored")
                scope.add_scope(self.db, str(self.shop))
                note = addnote.record(
                    self.db,
                    str(self.shop),
                    "now",
                    "Private " + action,
                    "you",
                    datetime.now(timezone.utc),
                )
                self.assertIn("Private " + action, self.get(port, path)[2])
                if action in ("forget", "erase"):
                    getattr(actions, action)(self.db, note)
                elif action == "ignore":
                    scope.ignore(self.db, str(self.shop))
                else:
                    scope.remove_scope(self.db, str(self.shop))
                body = self.get(port, path)[2]
                self.assertNotIn("Private " + action, body)
                if action in ("ignore", "uninstall"):
                    self.assertNotIn("feature", body)

    def test_board_makes_no_network_call(self):
        self.recorded()
        _, port, path = self.start(no_network=True)
        for _ in range(2):
            self.assertEqual(self.get(port, path)[0], 200)

    def test_board_reads_without_writes_migration_or_catchup(self):
        from tabstop.cli.commands.board import snapshot

        self.recorded()
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = self.db_path.read_bytes()
        with mock.patch.object(connection, "connect", side_effect=AssertionError("writable open")):
            self.assertEqual(len(snapshot(self.db_path, False)["changes"]), 1)
        self.assertEqual(self.db_path.read_bytes(), before)

    def test_old_absent_and_newer_schema(self):
        self.recorded()
        self.db.execute("DROP TABLE gate_events")
        self.db.execute("PRAGMA user_version = 18")
        self.assertEqual(self.data()["changes"], [])
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 18)
        self.assertFalse(
            self.db.execute("SELECT 1 FROM sqlite_master WHERE name='gate_events'").fetchone()
        )
        self.db.execute("PRAGMA user_version = 999")
        for args in (("board", "--json"), ("board",)):
            done = self.run_tabstop(*args)
            self.assertEqual((done.returncode, done.stdout), (2, ""))
            self.assertIn("uv tool upgrade tabstop", done.stderr)
        self.db.close()
        self.db_path.unlink()
        self.assertEqual(self.data()["changes"], [])
        self.assertFalse(self.db_path.exists())

    def test_upgrade_preserves_notes_and_todos(self):
        note = addnote.record(
            self.db, str(self.shop), "now", "Keep this note", "you", datetime.now(timezone.utc)
        )
        self.db.execute(
            "INSERT INTO todos VALUES ('t1', 'p', 'Keep this item', 'you', 'a', 'a', NULL)"
        )
        self.db.execute("DROP TABLE IF EXISTS gate_events")
        self.db.execute("PRAGMA user_version = 18")
        self.recorded()
        self.assertTrue(
            self.db.execute("SELECT 1 FROM note_rows WHERE ref = ?", (note,)).fetchone()
        )
        self.assertEqual(self.db.execute("SELECT text FROM todos").fetchone()[0], "Keep this item")
        self.assertGreater(self.db.execute("PRAGMA user_version").fetchone()[0], 18)

    def test_board_busy_port_error(self):
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            done = self.run_tabstop("board", "--port", str(occupied.getsockname()[1]))
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("--port", done.stderr)

    def test_json_golden_and_typed_fields(self):
        from tabstop.render import jsonfields

        self.recorded()
        self.db.execute("UPDATE gate_events SET at = '2026-12-12T00:00:00+00:00'")
        data = self.data()
        for change in data["changes"]:  # the id follows the folder, so only its shape is fixed
            self.assertRegex(change.pop("project_id"), r"^p[0-9a-f]+$")
        self.assertEqual(data, json.loads((FIXTURES / "board.json").read_text()))
        self.assertIn("board", jsonfields.FIELDS)

    def test_gate_success_refusals_and_help_golden(self):
        results = {
            "success": self.recorded().stdout,
            "gate": self.gate(gate="oops").stderr,
            "state": self.gate(state="oops").stderr,
            "project": self.gate(project="missing").stderr,
            "sha": self.gate(sha="").stderr,
            "risk": self.gate(gate="risk", state="skipped").stderr,
            "gate-help": self.run_tabstop("help", "gate").stdout,
            "board-help": self.run_tabstop("help", "board").stdout,
        }
        for name, output in results.items():
            with self.subTest(screen=name):
                self.assertEqual(output, json.loads((FIXTURES / "screens.json").read_text())[name])

    def test_gate_only_project_survives_rebuild(self):
        from tabstop.store import reader

        self.recorded()
        before = self.data()
        reader.rebuild(self.db, self.root)
        self.assertEqual(self.data(), before)

    def test_display_drops_link_changed_by_fresh_cleaning(self):
        self.recorded()
        self.db.execute(
            "UPDATE gate_events SET link = ?", ("https://example.com/?path=/home/user/file",)
        )
        self.assertIsNone(self.data()["changes"][0]["gates"][2]["link"])
        self.db.execute(
            "UPDATE gate_events SET link = ?", ("https://example.com/?token=ghp_" + "A" * 36,)
        )
        self.assertIsNone(self.data()["changes"][0]["gates"][2]["link"])

    def test_separate_branches_keep_identity_when_display_is_masked(self):
        for suffix in ("A", "B"):
            self.recorded(branch="feature/ghp_" + suffix * 36)
        data = self.data()
        self.assertEqual(len(data["changes"]), 2)
        self.assertEqual(data["changes"][0]["branch"], data["changes"][1]["branch"])
        self.assertEqual(
            self.db.execute("SELECT COUNT(DISTINCT branch) FROM gate_events").fetchone()[0], 2
        )

    def test_latest_completion_controls_hiding_and_boundary(self):
        self.recorded(gate="merged")
        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        self.db.execute("UPDATE gate_events SET at = ?", (old,))
        self.recorded(gate="released", state="running")
        self.assertEqual(len(self.data()["changes"]), 1)
        self.recorded(gate="released")
        self.assertEqual(len(self.data()["changes"]), 1)

    def test_page_groups_changes_by_project_with_friendly_times(self):
        from tabstop.core import clock as core_clock
        from tabstop.render import board as page_module

        raw = "2026-12-12T15:30:33.965461+00:00"
        gate = {"gate": "red", "state": "pass", "id": 1, "at": raw, "note": "n", "link": None}
        base = {"sha": "a1b2c3d", "late": [], "gates": [gate]}
        note = {"id": "n1", "text": "Working", "at": raw}
        model = {
            "board": 1,
            "gates": ["red"],
            "changes": [
                dict(base, project="demo", project_id="p1", branch="one", now=note),
                dict(base, project="demo", project_id="p1", branch="two", now=note),
            ],
        }
        html = page_module.page(model)
        self.assertEqual(html.count("<h2>demo</h2>"), 1)
        self.assertEqual(html.count("<h3>"), 2)
        self.assertIn("<h3>one · a1b2c3d</h3>", html)
        self.assertNotIn(raw, html)
        self.assertNotIn("965461", html)
        self.assertIn(core_clock.stamp(raw), html)
        self.assertEqual(html.count("Working"), 1)

    def test_page_keeps_projects_that_clean_alike_apart(self):
        from tabstop.render import board as page_module

        gate = {"gate": "red", "state": None, "id": None, "at": None, "note": None, "link": None}

        def change(pid, text):
            now = {"id": pid, "text": text, "at": "2026-12-12T15:30:33+00:00"}
            return {
                "project": "same",
                "project_id": pid,
                "branch": "b",
                "sha": "abc",
                "now": now,
                "late": [],
                "gates": [gate],
            }

        model = {
            "board": 1,
            "gates": ["red"],
            "changes": [change("p1", "First"), change("p2", "Second")],
        }
        html = page_module.page(model)
        self.assertEqual(html.count("<h2>same</h2>"), 2)
        self.assertIn("First", html)
        self.assertIn("Second", html)

    def test_gate_help_describes_each_argument(self):
        text = self.run_tabstop("help", "gate").stdout
        for line in ("the project's name", "the branch name", "waiting, running, pass"):
            self.assertIn(line, text)
        self.assertIn("contract, red, green", text)
        self.assertIn("skipped for any gate except risk", " ".join(text.split()))

    def test_json_keeps_exact_times(self):
        self.recorded()
        self.assertRegex(self.data()["changes"][0]["gates"][2]["at"], r"T\d\d:\d\d:\d\d\.\d+")

    def test_documentation_and_local_sync_class(self):
        for name in ("README.md", "docs/reference.md", "CHANGELOG.md"):
            content = (ROOT / name).read_text()
            self.assertIn("tabstop gate", content)
            self.assertIn("tabstop board", content)
        classes = json.loads((ROOT / "docs/sync-classes.json").read_text())
        self.assertEqual(classes["tables"]["gate_events"]["class"], "L")


if __name__ == "__main__":
    unittest.main()
