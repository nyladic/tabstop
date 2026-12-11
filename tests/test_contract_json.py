"""JSON contract 2: `status`, `search`, `show` and `whats-new` with --json, as a program decodes
them. Each test runs the real command against a scratch store. docs/json-contract.md lists the
decisions."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession, FakeSubagent
from tabstop.core import contracttext as ct
from tabstop.store import connection, meta
from tabstop.store import reader as store_reader
from test_cli import RECENT
from test_output import Screen

ID = re.compile(r"\A[a-z0-9]{6,64}\Z")
TIME = re.compile(r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
CURSOR = re.compile(r"\A[A-Za-z0-9._:-]{1,128}\Z")
# home roots, kept apart from the names so the hygiene check sees no real home path
HOME, MAC = "/home", "/Users"
UPGRADE = "The store is from an older Tabstop, so run any plain tabstop command once to upgrade it"
# built in pieces so no scanner mistakes a fixture for a real credential
GITHUB = "gh" + "p_" + "a1B2c3D4e5" * 3
AWS = "AK" + "IA" + "ABCDEFGH12345678"
SECRETS = {
    "github": GITHUB,
    "aws": AWS,
    "openai": "sk" + "-" + "x1y2z3w4v5" * 3,
    "pem": "-----BEGIN " + "PRIVATE KEY-----",
    "slack": "xox" + "b-123456",
    "bearer": "Bearer " + "q" * 24,
}
ERROR_CODES = (
    "unknown_project ambiguous_project unknown_id ambiguous_id bad_request not_ready internal"
).split()
MOST_DECIDED = 10
LIMITS = {
    "decided": 10,
    "rules": 10,
    "commits": 10,
    "tests": 10,
    "problems": 10,
}
BAD_SHAPE = (
    re.compile(r"-----BEGIN |ghp_|github_pat_"),
    re.compile(r"AKIA[A-Z0-9]{16}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20}"),
    re.compile(r"xox[baprs]-"),
    re.compile(r"Bearer [\x21-\x7e]{20}"),
)


def when(case, value):
    """A time the way the reader program parses it: RFC 3339, UTC, with a time of day."""
    case.assertRegex(value, TIME)
    datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def clean(case, text, limit, multiline=False, empty=False):
    """The rules every free-text field of the contract shares."""
    case.assertIsInstance(text, str)
    case.assertLessEqual(len(text.encode()), limit, text)
    if not empty:
        case.assertGreater(len(text), 0)
    for char in text:
        case.assertFalse(
            (char < " " and not (multiline and char == "\n")) or char == "\x7f", repr(text)
        )
    for shape in BAD_SHAPE:
        case.assertIsNone(shape.search(text), text)


def keys(case, data, names):
    case.assertIs(type(data), dict)
    case.assertEqual(sorted(data), sorted(names))


def item(case, one, limit=400):
    keys(case, one, ("id", "date", "text"))
    case.assertRegex(one["id"], ID)
    when(case, one["date"])
    clean(case, one["text"], limit)


def check_status(case, doc):
    keys(case, doc, ("contract", "kind", "as_of", "projects"))
    case.assertIs(type(doc["contract"]), int)
    case.assertEqual((doc["contract"], doc["kind"]), (2, "status"))
    when(case, doc["as_of"])
    case.assertIs(type(doc["projects"]), list)
    case.assertLessEqual(len(doc["projects"]), 50)
    for project in doc["projects"]:
        keys(
            case,
            project,
            ("name branch last_active stopped_at decided rules commits tests problems").split(),
        )
        clean(case, project["name"], 400)
        clean(case, project["branch"], 400, empty=True)
        when(case, project["last_active"])
        if project["stopped_at"] is not None:
            item(case, project["stopped_at"])
        for name, most in LIMITS.items():
            case.assertIs(type(project[name]), list)
            case.assertLessEqual(len(project[name]), most, name)
        for name in ("decided", "rules"):
            for one in project[name]:
                item(case, one)
        for commit in project["commits"]:
            keys(case, commit, ("sha", "subject", "date"))
            case.assertRegex(commit["sha"], r"\A[0-9a-f]{7,40}\Z")
            clean(case, commit["subject"], 200)
            when(case, commit["date"])
        for test in project["tests"]:
            keys(case, test, ("command", "verdict", "evidence", "date"))
            clean(case, test["command"], 80)
            case.assertIn(test["verdict"], ("passed", "failed", "unclear"))
            case.assertIn(test["evidence"], ("exit_status", "output", "none"))
            case.assertEqual(test["evidence"] == "none", test["verdict"] == "unclear")
            when(case, test["date"])
        for problem in project["problems"]:
            clean(case, problem, 300)


def check_search(case, doc):
    keys(case, doc, ("contract", "kind", "query", "total", "results", "notes"))
    case.assertIs(type(doc["contract"]), int)
    case.assertEqual((doc["contract"], doc["kind"]), (2, "search"))
    clean(case, doc["query"], 200)
    case.assertIs(type(doc["results"]), list)
    case.assertIs(type(doc["notes"]), list)
    case.assertLessEqual(len(doc["results"]), 20)
    case.assertLessEqual(len(doc["notes"]), 5)
    case.assertIs(type(doc["total"]), int)
    case.assertGreaterEqual(doc["total"], len(doc["results"]))
    for hit in doc["results"]:
        keys(case, hit, ("id", "project", "who", "time", "snippet"))
        case.assertRegex(hit["id"], ID)
        clean(case, hit["project"], 400)
        case.assertIn(hit["who"], ("you", "ai", "script"))
        when(case, hit["time"])
        clean(case, hit["snippet"], 240, empty=True)
    for one in doc["notes"]:
        item(case, one)


def check_show(case, doc):
    keys(case, doc, "contract kind id project type turn note truncated".split())
    case.assertIs(type(doc["contract"]), int)
    case.assertEqual((doc["contract"], doc["kind"]), (2, "show"))
    case.assertRegex(doc["id"], ID)
    clean(case, doc["project"], 400)
    case.assertIn(doc["type"], ("message", "note"))
    case.assertIs(type(doc["truncated"]), bool)
    case.assertIs(type(doc["turn"]), list)
    case.assertLessEqual(len(doc["turn"]), 16)
    for message in doc["turn"]:
        keys(case, message, ("who", "time", "text"))
        case.assertIn(message["who"], ("you", "ai", "script"))
        when(case, message["time"])
        clean(case, message["text"], 2000, multiline=True, empty=True)
    if doc["type"] == "message":
        case.assertIsNone(doc["note"])
        case.assertTrue(doc["turn"])
    else:
        case.assertEqual(doc["turn"], [])
        note = doc["note"]
        keys(case, note, ("kind", "text", "history"))
        case.assertIn(note["kind"], ("state", "decided", "rule"))
        clean(case, note["text"], 2000, multiline=True, empty=True)
        case.assertIs(type(note["history"]), list)
        case.assertLessEqual(len(note["history"]), 10)
        for one in note["history"]:
            item(case, one)


def check_new(case, doc):
    keys(case, doc, ("contract", "kind", "cursor", "reset", "dropped", "events"))
    case.assertIs(type(doc["contract"]), int)
    case.assertEqual((doc["contract"], doc["kind"]), (2, "whats_new"))
    case.assertRegex(doc["cursor"], CURSOR)
    case.assertIs(type(doc["reset"]), bool)
    case.assertIs(type(doc["dropped"]), int)
    case.assertGreaterEqual(doc["dropped"], 0)
    case.assertIs(type(doc["events"]), list)
    case.assertLessEqual(len(doc["events"]), 50)
    for event in doc["events"]:
        keys(case, event, ("id", "time", "project", "type", "text"))
        case.assertRegex(event["id"], ID)
        when(case, event["time"])
        clean(case, event["project"], 80)
        case.assertIn(event["type"], ("commit", "test", "note"))
        clean(case, event["text"], 120)


CHECKS = {"status": check_status, "search": check_search, "show": check_show}


class Contract(Screen):
    """One store with a few projects, and the four calls as a reader program makes them."""

    def call(self, *arguments, valid=True, read=True):
        """Run one call, return (exit code, document, stderr). A success is checked as the
        a program would decode it; a failure must carry an error document."""
        if read:  # a contract call reads no transcript, hooks and other commands store them
            self.run_tabstop()
        found = self.run_tabstop(*arguments)
        self.assertTrue(found.stdout.endswith("\n") or not found.stdout, found.stdout)
        doc = json.loads(found.stdout)
        self.assertTrue(found.stdout.isascii())
        self.assertEqual(doc["contract"], 2)
        if found.returncode:
            keys(self, doc, ("contract", "kind", "error"))
            self.assertEqual(doc["kind"], "error")
            keys(self, doc["error"], ("code", "message"))
            clean(self, doc["error"]["message"], 300)
            self.assertNotRegex(doc["error"]["message"], r"(^|[^\w.-])/|\\|~")
        elif valid:
            check = CHECKS.get(arguments[0], check_new)
            check(self, doc)
        return found.returncode, doc, found.stderr

    def answered(self, doc: dict) -> dict:
        """A document a test reads as a success. An error fails with its own message, so the
        cause shows on any platform instead of a missing key."""
        if doc.get("kind") == "error":
            self.fail(f"the contract answered an error, {doc['error']}")
        return doc

    def status(self, *project):
        return self.answered(
            self.call("status", "--json", *(("--", *project) if project else ()))[1]
        )

    def search(self, query):
        return self.answered(self.call("search", "--json", "--", query)[1])

    def show(self, ref):
        return self.call("show", "--json", "--", ref)

    def new(self, since=None):
        arguments = ["whats-new", "--json", *(["--since", since] if since else [])]
        return self.answered(self.call(*arguments)[1])

    def talk(self, name, cwd, *lines, at=RECENT, ai=True):
        """One session that says its lines. Names are long so their ids are 6 characters or more."""
        s = FakeSession(self.root, name, cwd=cwd, at=at)
        s.typed(f"please work on {Path(cwd).name}")
        (s.ai if ai else s.typed)("\n".join(lines))
        return s

    def ended(self, session):
        """With a folder ignored, a turn counts once it has ended, as with the next prompt."""
        session.typed("next")
        return session

    def real(self, name):
        """A folder that exists, for the tests that ignore it (ignore wants a real one)."""
        if not hasattr(self, "outside"):
            # not under the temporary folder, where a project is thrown away and never listed
            self.outside = Path(
                tempfile.mkdtemp(prefix="contract-", dir=Path(__file__).parent.parent)
            )
            self.addCleanup(shutil.rmtree, self.outside, True)
        folder = self.outside / name
        folder.mkdir(exist_ok=True)
        return str(folder)

    def shop(self, cwd="/work/shop"):
        return self.talk(
            "shopsession",
            cwd,
            "tabstop state: shop.py has a delivery fee of 40",
            "tabstop decided: add a pdf export",
            "tabstop decided: the delivery fee is 40, because you changed it",
            "tabstop rule: use the standard library",
        )

    def ref_of(self, project, name, text):
        for one in self.status(project)["projects"][0][name]:
            if text in one["text"]:
                return one["id"]
        self.fail(f"no {name} item with {text}")

    def store(self, sql, *values):
        db = connection.connect(self.db_path)
        try:
            return [tuple(row) for row in db.execute(sql, values).fetchall()]
        finally:
            db.close()

    def add_run(self, project, command, result, at, ref="r1", seq=None):
        self.run_tabstop()  # reads the transcripts, as a hook would
        db = connection.connect(self.db_path)
        try:
            owner = next(
                row
                for row in db.execute("SELECT DISTINCT project, cwd, root FROM event_rows")
                if Path(row["root"]).name == project
            )
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
                "source, cwd, root, seq, changed_seq, call_byte) VALUES "
                "(?, 'shopsession', ?, 'e', ?, ?, ?, 't', ?, ?, ?, 0, 0)",
                (
                    owner["project"],
                    ref,
                    at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    command,
                    result,
                    owner["cwd"],
                    owner["root"],
                    seq if seq is not None else meta.next_seq(db),
                ),
            )
            db.execute("COMMIT")
        finally:
            db.close()


class Golden(unittest.TestCase):
    """The documents the reader program's own tests decode, checked by the same rules as our
    output."""

    FIXTURES = Path(__file__).resolve().parent / "fixtures" / "contract"

    def load(self, name):
        return json.loads((self.FIXTURES / name).read_text())

    def test_the_golden_documents_pass_our_checks(self):
        check_status(self, self.load("status.json"))
        check_search(self, self.load("search.json"))
        check_show(self, self.load("show.json"))
        check_show(self, self.load("show_note.json"))
        check_new(self, self.load("whats_new.json"))

    def test_the_golden_error_document_has_the_error_shape(self):
        doc = self.load("error.json")
        keys(self, doc, ("contract", "kind", "error"))
        keys(self, doc["error"], ("code", "message"))
        self.assertIn(
            doc["error"]["code"],
            ERROR_CODES,
        )


class Framing(Contract):
    def test_each_call_prints_one_json_object_with_its_kind(self):
        self.shop()
        self.assertEqual(self.status()["kind"], "status")
        self.assertEqual(self.search("delivery")["kind"], "search")
        self.assertEqual(self.new()["kind"], "whats_new")
        ref = self.ref_of("shop", "decided", "pdf")
        self.assertEqual(self.show(ref)[1]["kind"], "show")

    def test_output_is_ascii_whatever_the_text(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: añadir exportación 日本語")
        self.run_tabstop()
        out = self.run_tabstop("status", "--json").stdout
        self.assertTrue(out.isascii())
        self.assertIn(
            "añadir exportación 日本語", json.loads(out)["projects"][0]["decided"][0]["text"]
        )

    def test_stderr_never_carries_a_document(self):
        self.shop()
        ref = self.ref_of("shop", "decided", "pdf")
        for arguments in (
            ("status", "--json"),
            ("search", "--json", "--", "delivery"),
            ("show", "--json", "--", ref),
            ("whats-new", "--json"),
        ):
            found = self.run_tabstop(*arguments)
            self.assertEqual(found.returncode, 0)
            self.assertNotIn("{", found.stderr)
            self.assertNotIn("contract", found.stderr)

    def test_a_project_starting_with_a_dash_is_data(self):
        self.shop()
        code, doc, _ = self.call("status", "--json", "--", "-shop")
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_project"))

    def test_a_query_starting_with_a_dash_is_data(self):
        self.shop()
        self.assertEqual(self.search("-delivery")["query"], "-delivery")
        self.assertEqual(self.search("--fee")["kind"], "search")

    def test_an_id_starting_with_a_dash_is_data(self):
        self.shop()
        code, doc, _ = self.show("-abcdef")
        self.assertEqual((code, doc["error"]["code"]), (2, "bad_request"))

    def test_an_unknown_flag_is_a_bad_request_document(self):
        self.shop()
        code, doc, _ = self.call("status", "--json", "--bogus")
        self.assertEqual((code, doc["error"]["code"]), (2, "bad_request"))

    def test_help_on_a_contract_call_is_a_bad_request_document(self):
        self.shop()
        for arguments in (
            ("status", "--json", "--help"),
            ("status", "--json", "-h"),
            ("search", "x", "--json", "--help"),
            ("show", "x", "--json", "-h"),
            ("whats-new", "--json", "--help"),
            ("status", "--help", "--json", "--bogus"),
        ):
            code, doc, _ = self.call(*arguments)
            self.assertEqual((code, doc["error"]["code"]), (2, "bad_request"), arguments)

    def test_no_flag_can_be_abbreviated(self):
        self.shop()
        for arguments in (
            ("status", "--j"),
            ("status", "--jso"),
            ("whats-new", "--jso"),
            ("search", "x", "--j"),
            ("status", "--pend"),
            ("status", "--decis"),
            ("--ver",),
        ):
            found = self.run_tabstop(*arguments)
            self.assertEqual(found.returncode, 2, arguments)
            self.assertIn("does not know", found.stderr, arguments)

    def test_plain_help_still_prints_usage(self):
        found = self.run_tabstop("status", "--help")
        self.assertEqual(found.returncode, 0)
        self.assertIn("usage", found.stdout.lower())

    def test_a_missing_argument_is_a_bad_request_document(self):
        self.shop()
        for arguments in (
            ("search", "--json"),
            ("show", "--json"),
            ("whats-new", "--json", "--since"),
        ):
            code, doc, _ = self.call(*arguments)
            self.assertEqual((code, doc["error"]["code"]), (2, "bad_request"), arguments)

    def test_whats_new_without_json_is_refused_on_stderr(self):
        self.shop()
        found = self.run_tabstop("whats-new")
        self.assertEqual(found.returncode, 2)
        self.assertEqual(found.stdout, "")

    def test_colour_is_never_printed_on_a_terminal(self):
        self.shop()
        ref = self.ref_of("shop", "decided", "pdf")
        for arguments in (
            ("status", "--json"),
            ("search", "--json", "--", "delivery"),
            ("show", "--json", "--", ref),
            ("whats-new", "--json"),
        ):
            out = self.run_tty(*arguments)
            self.assertNotIn("\x1b", out, arguments)
            json.loads(out)


class Errors(Contract):
    seeded = False

    def test_not_installed_is_not_ready(self):
        self.talk("shopsession", "/work/shop", "tabstop state: here")
        for arguments in (
            ("status", "--json"),
            ("search", "--json", "--", "here"),
            ("show", "--json", "--", "abcdefgh"),
            ("whats-new", "--json"),
            ("--json", "status"),  # --json before the command is the same contract call
            ("--json", "search", "--", "here"),
            ("--json", "whats-new"),
        ):
            code, doc, _ = self.call(*arguments)
            self.assertEqual((code, doc["error"]["code"]), (3, "not_ready"), arguments)

    def test_a_store_of_another_version_is_not_ready_without_a_path(self):
        db = sqlite3.connect(self.db_path)
        db.execute("PRAGMA user_version = 999")
        db.close()
        code, doc, _ = self.call("status", "--json")
        self.assertEqual((code, doc["error"]["code"]), (3, "not_ready"))
        self.assertNotIn(str(self.dir), doc["error"]["message"])


class Unusable(Contract):
    def test_a_store_that_cannot_be_opened_is_not_ready(self):
        self.shop()
        self.env["TABSTOP_DB"] = str(self.dir)  # a folder, not a file
        code, doc, _ = self.call("status", "--json", read=False)
        self.assertEqual((code, doc["error"]["code"]), (3, "not_ready"))
        self.assertNotIn(str(self.dir), doc["error"]["message"])

    def test_an_unexpected_failure_is_a_fixed_internal_error(self):
        from unittest import mock

        from tabstop.cli import main

        self.shop()
        out = io.StringIO()
        with (
            mock.patch.dict("os.environ", self.env),
            mock.patch.object(sys, "argv", ["tabstop", "status", "--json"]),
            mock.patch(
                "tabstop.cli.commands.contract.status_document", side_effect=RuntimeError(GITHUB)
            ),
            mock.patch.object(sys, "stdout", out),
            self.assertRaises(SystemExit) as ended,
        ):
            main.main()
        doc = json.loads(out.getvalue())
        self.assertEqual(ended.exception.code, 1)
        self.assertEqual((doc["kind"], doc["error"]["code"]), ("error", "internal"))
        self.assertEqual(
            doc["error"]["message"], "Tabstop hit an unexpected problem and gave no answer"
        )


class Deadline(Contract):
    def test_git_is_not_asked_again_after_its_time_is_up(self):
        from unittest import mock

        from tabstop.cli import main

        folder = self.repo("shop", commits=2)
        self.talk("shopsession", str(folder), "tabstop state: here")
        self.run_tabstop()
        out = io.StringIO()
        with (
            mock.patch.dict("os.environ", self.env),
            mock.patch.object(sys, "argv", ["tabstop", "status", "--json", "--", "shop"]),
            mock.patch("tabstop.cli.commands.contract.GIT_SECONDS", 0),
            mock.patch.object(sys, "stdout", out),
        ):
            main.main()
        project = json.loads(out.getvalue())["projects"][0]
        self.assertEqual((project["branch"], project["commits"]), ("", []))
        self.assertIn("commits and branch were not read in time", project["problems"])


class Failures(Contract):
    def test_an_unknown_project_is_exit_2(self):
        self.shop()
        code, doc, _ = self.call("status", "--json", "--", "nope")
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_project"))

    def test_a_project_two_folders_share_is_ambiguous(self):
        self.talk("firstsession", "/work/one/shop", "tabstop state: one")
        self.talk("secondsession", "/work/two/shop", "tabstop state: two")
        code, doc, _ = self.call("status", "--json", "--", "shop")
        self.assertEqual((code, doc["error"]["code"]), (2, "ambiguous_project"))

    def test_an_ignored_project_is_unknown(self):
        self.shop(self.real("shop"))
        self.run_tabstop("ignore", self.real("shop"))
        code, doc, _ = self.call("status", "--json", "--", "shop")
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_project"))

    def test_unknown_and_wrongly_shaped_ids(self):
        self.shop()
        code, doc, _ = self.show("abcdef0123")
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_id"))
        for bad in ("ABCDEF", "abc", "abc-def-ghi", "a" * 65):
            code, doc, _ = self.show(bad)
            self.assertEqual((code, doc["error"]["code"]), (2, "bad_request"), bad)

    def test_an_ambiguous_prefix_is_ambiguous_id(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("alpha one", uuid="aaaaaa111111-x")
        s.typed("alpha two", uuid="aaaaaa222222-x")
        code, doc, _ = self.show("aaaaaa")
        self.assertEqual((code, doc["error"]["code"]), (2, "ambiguous_id"))

    def test_a_forgotten_id_does_not_make_a_visible_prefix_ambiguous(self):
        self.talk("firstsession", "/work/shop", "tabstop decided: alpha thing")
        one = self.ref_of("shop", "decided", "alpha thing")
        s = FakeSession(self.root, "othersession", cwd="/work/shop", at=RECENT)
        s.typed("beta", uuid=one[:7] + "zzz")  # prints with the same first seven characters
        self.run_tabstop("forget", one, "--yes")
        code, doc, _ = self.show(one[:7])
        self.assertEqual(code, 0)
        self.assertEqual(doc["type"], "message")

    def test_an_empty_search_is_a_bad_request(self):
        self.shop()
        code, doc, _ = self.call("search", "--json", "--", "")
        self.assertEqual((code, doc["error"]["code"]), (2, "bad_request"))

    def test_an_error_never_echoes_a_token_or_a_path(self):
        self.shop()
        for text in (
            GITHUB,
            "/etc/passwd",
            "/home/user/private",
            "C:\\\\x",
            "\\\\\\\\server\\private\\file",
            "~/secret",
            "a/b",
            "x " + AWS,
        ):
            code, doc, _ = self.call("status", "--json", "--", text)
            self.assertEqual(code, 2)
            self.assertNotIn("/etc", doc["error"]["message"])
            self.assertNotIn("/home", doc["error"]["message"])
            self.assertNotIn("~/", doc["error"]["message"])
            self.assertNotIn("\\", doc["error"]["message"])
            self.assertNotIn("private", doc["error"]["message"])
            self.assertNotIn("server", doc["error"]["message"])
            for shape in BAD_SHAPE:
                self.assertIsNone(shape.search(doc["error"]["message"]), text)
        self.assertIn(
            "[redacted]", self.call("status", "--json", "--", GITHUB)[1]["error"]["message"]
        )
        message = self.call("status", "--json", "--", "/home/user/private")[1]["error"]["message"]
        self.assertIn("[path]", message)
        self.assertNotIn("user", message)

    def test_an_error_message_stays_one_short_line(self):
        self.shop()
        code, doc, _ = self.call("status", "--json", "--", "é" * 190)
        self.assertEqual(code, 2)
        self.assertLessEqual(len(doc["error"]["message"].encode()), 300)


class StatusAll(Contract):
    def test_every_project_newest_activity_first(self):
        self.talk(
            "firstsession",
            "/work/alpha",
            "tabstop state: alpha here",
            at=RECENT - timedelta(days=2),
        )
        self.talk("secondsession", "/work/beta", "tabstop state: beta here")
        names = [project["name"] for project in self.status()["projects"]]
        self.assertEqual(names, ["beta", "alpha"])

    def test_one_project_is_exactly_that_one(self):
        self.talk("firstsession", "/work/alpha", "tabstop state: alpha here")
        self.talk("secondsession", "/work/beta", "tabstop state: beta here")
        self.assertEqual([p["name"] for p in self.status("alpha")["projects"]], ["alpha"])

    def test_at_most_fifty_projects(self):
        for number in range(52):
            self.talk(
                f"session{number:02d}x", f"/work/p{number:02d}", f"tabstop state: p{number} here"
            )
        self.assertEqual(len(self.status()["projects"]), 50)

    def test_a_project_in_a_temporary_folder_is_listed(self):
        folder = self.repo("shop", commits=1)
        self.talk("shopsession", str(folder), "tabstop state: here")
        self.assertEqual([p["name"] for p in self.status()["projects"]], ["shop"])

    def test_a_project_name_may_be_the_id_or_the_plain_name(self):
        self.talk("firstsession", "/work/alpha", "tabstop state: alpha here")
        self.assertEqual(self.status("ALPHA")["projects"][0]["name"], "alpha")

    def test_a_shared_name_shows_its_parent_folder(self):
        self.talk("firstsession", "/work/one/shop", "tabstop state: one")
        self.talk("secondsession", "/work/two/shop", "tabstop state: two")
        names = sorted(p["name"] for p in self.status()["projects"])
        self.assertEqual(len(set(names)), 2)
        self.assertTrue(all("shop" in name for name in names))


class StatusOne(Contract):
    def test_the_fields_of_a_project(self):
        self.shop()
        project = self.status("shop")["projects"][0]
        self.assertEqual(project["name"], "shop")
        self.assertEqual(project["branch"], "")
        self.assertIn("delivery fee of 40", project["stopped_at"]["text"])
        self.assertEqual(
            [i["text"] for i in project["decided"]],
            ["the delivery fee is 40, because you changed it", "add a pdf export"],
        )
        self.assertEqual(len(project["decided"]), 2)
        self.assertEqual(project["rules"][0]["text"], "use the standard library")
        self.assertEqual((project["commits"], project["tests"], project["problems"]), ([], [], []))

    def test_stopped_at_is_null_without_a_state_note(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: only a todo")
        self.assertIsNone(self.status("shop")["projects"][0]["stopped_at"])

    def test_item_ids_open_in_show(self):
        self.shop()
        for name in ("decided", "rules"):
            ref = self.status("shop")["projects"][0][name][0]["id"]
            code, doc, _ = self.show(ref)
            self.assertEqual((code, doc["type"]), (0, "note"), name)

    def test_branch_and_commits_come_from_git(self):
        folder = self.repo("shop", commits=3)
        self.talk("shopsession", str(folder), "tabstop state: here")
        project = self.status("shop")["projects"][0]
        self.assertEqual(project["branch"], "main")
        self.assertEqual(
            [c["subject"] for c in project["commits"]],
            ["commit number 2", "commit number 1", "commit number 0"],
        )

    def test_a_commit_carries_a_subject_and_nothing_else_of_the_message(self):
        folder = self.repo("shop", commits=0)
        git = [
            "git",
            "-C",
            str(folder),
            "-c",
            "user.name=Ann Author",
            "-c",
            "user.email=ann@example.org",
        ]
        subprocess.run(
            [*git, "commit", "-q", "--allow-empty", "-m", "the subject\n\nthe body words"],
            check=True,
        )
        self.talk("shopsession", str(folder), "tabstop state: here")
        self.run_tabstop()
        out = self.run_tabstop("status", "--json", "--", "shop").stdout
        self.assertIn("the subject", out)
        for leak in ("the body words", "Ann Author", "ann@example.org", str(folder)):
            self.assertNotIn(leak, out)

    def test_lists_are_capped(self):
        lines = [f"tabstop decided: item {n:02d}" for n in range(25)]
        lines += [f"tabstop decided: choice {n:02d}, because" for n in range(12)]
        lines += [f"tabstop rule: rule {n:02d}" for n in range(12)]
        self.talk("shopsession", "/work/shop", *lines)
        project = self.status("shop")["projects"][0]
        self.assertEqual(len(project["decided"]), MOST_DECIDED)
        self.assertEqual(len(project["decided"]), 10)
        self.assertEqual(len(project["rules"]), 10)

    def test_commits_tests_and_problems_are_capped_at_ten(self):
        folder = self.repo("shop", commits=14)
        lines = ["tabstop state: here"] + [f"tabstop decided broken format {n}" for n in range(13)]
        self.talk("shopsession", str(folder), *lines)
        for number in range(13):
            self.add_run(
                "shop",
                f"make t{number}",
                "passed",
                RECENT - timedelta(hours=1, minutes=number),
                f"r{number}",
            )
        project = self.status("shop")["projects"][0]
        self.assertEqual(len(project["commits"]), 10)
        self.assertEqual(len(project["tests"]), 10)
        self.assertEqual(len(project["problems"]), 10)

    def test_every_list_is_newest_first(self):
        folder = self.repo("shop", commits=3)
        for number in range(3):
            self.talk(
                f"session{number}x",
                str(folder),
                f"tabstop decided: item {number}",
                f"tabstop decided: choice {number}, because",
                f"tabstop rule: rule {number}",
                f"tabstop decided broken format {number}",
                at=RECENT - timedelta(hours=3 - number),
            )
            self.add_run(
                "shop",
                f"make t{number}",
                "passed",
                RECENT - timedelta(hours=3 - number),
                f"r{number}",
            )
        project = self.status("shop")["projects"][0]
        for name in ("decided", "rules"):
            dates = [one["date"] for one in project[name]]
            self.assertEqual(len(set(dates)), 3, name)
            self.assertEqual(dates, sorted(dates, reverse=True), name)
        self.assertEqual(
            [t["command"] for t in project["tests"]], ["make t2", "make t1", "make t0"]
        )
        self.assertEqual(
            [c["subject"] for c in project["commits"]],
            ["commit number 2", "commit number 1", "commit number 0"],
        )
        problems = [p for p in project["problems"] if "format" in p]
        self.assertEqual(len(problems), 3)
        self.assertEqual([p[-1] for p in problems], ["2", "1", "0"])

    def test_test_runs_say_how_the_verdict_was_reached(self):
        self.shop()
        base = RECENT - timedelta(hours=1)
        self.add_run("shop", "python3 -m unittest", "passed", base, "r1")
        self.add_run("shop", "pytest -q", "output says failed", base + timedelta(minutes=1), "r2")
        self.add_run("shop", "make lint", "unclear", base + timedelta(minutes=2), "r3")
        tests = self.status("shop")["projects"][0]["tests"]
        self.assertEqual(
            [(t["command"], t["verdict"], t["evidence"]) for t in tests],
            [
                ("make lint", "unclear", "none"),
                ("pytest -q", "failed", "output"),
                ("python3 -m unittest", "passed", "exit_status"),
            ],
        )

    def test_a_long_item_is_cut_to_400_bytes_with_dots_and_whitespace_collapses(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: spaced   words\t" + "word " * 120)
        text = self.status("shop")["projects"][0]["decided"][0]["text"]
        self.assertLessEqual(len(text.encode()), 400)
        self.assertTrue(text.endswith("..."))
        self.assertTrue(text.startswith("spaced words word word"))
        self.assertNotIn("  ", text)

    def test_a_command_the_credential_filter_matches_is_redacted_whole(self):
        self.shop()
        self.add_run("shop", "pytest --token=abcdefgh12 -q", "passed", RECENT - timedelta(hours=1))
        tests = self.status("shop")["projects"][0]["tests"]
        self.assertEqual([t["command"] for t in tests], ["[redacted]"])
        events = [e["text"] for e in self.new()["events"] if e["type"] == "test"]
        self.assertEqual(events, ["[redacted]"])

    def test_a_secret_flag_is_a_credential_and_hides_the_command(self):
        """The screens and the reader program read one pattern source, so --password x is a
        credential here too."""
        self.shop()
        self.add_run("shop", "--password hunter2hunter2", "passed", RECENT - timedelta(hours=1))
        tests = self.status("shop")["projects"][0]["tests"]
        self.assertEqual([t["command"] for t in tests], ["[redacted]"])

    def test_a_command_left_empty_by_the_secret_stripper_is_dropped(self):
        self.shop()
        self.add_run("shop", "Bearer", "passed", RECENT - timedelta(hours=1))
        self.assertEqual(self.status("shop")["projects"][0]["tests"], [])

    def test_a_test_command_is_cut_to_eighty_bytes_and_stripped_of_secrets(self):
        self.shop()
        base = RECENT - timedelta(hours=1)
        self.add_run("shop", "pytest --cov " + "z" * 30 + " -q " + "x" * 100, "passed", base)
        command = self.status("shop")["projects"][0]["tests"][0]["command"]
        self.assertLessEqual(len(command.encode()), 80)
        self.assertTrue(command.endswith("..."))

    def test_the_problem_lines_are_real_problems(self):
        self.talk(
            "shopsession", "/work/shop", "tabstop state: here", "tabstop decided broken format"
        )
        problems = self.status("shop")["projects"][0]["problems"]
        self.assertTrue(problems)
        self.assertLessEqual(len(problems), 10)


class StatusPrivacy(Contract):
    def test_forgotten_and_erased_notes_never_appear(self):
        self.shop()
        ref = self.ref_of("shop", "decided", "pdf")
        rule = self.ref_of("shop", "rules", "standard")
        self.run_tabstop("forget", ref, "--yes")
        self.run_tabstop("erase", rule, "--yes")
        project = self.status("shop")["projects"][0]
        self.assertNotIn("add a pdf export", [i["text"] for i in project["decided"]])
        self.assertEqual(project["rules"], [])

    def test_an_ignored_folder_is_absent_from_every_listing(self):
        self.ended(self.shop())
        self.talk("othersession", self.real("other"), "tabstop state: other here")
        self.run_tabstop("ignore", self.real("other"))
        names = [p["name"] for p in self.status()["projects"]]
        self.assertEqual(names, ["shop"])

    def test_no_raw_message_no_path_no_store_location(self):
        self.shop()
        tools = FakeSession(self.root, "toolsession", cwd="/work/shop", at=RECENT)
        tools.tool("ls /work/shop")  # its result is the text "secret tool output"
        self.assertIn("secret tool output", tools.path.read_text())  # the positive control
        out = (
            self.run_tabstop("status", "--json").stdout
            + self.run_tabstop("whats-new", "--json").stdout
        )
        for leak in (
            "secret tool output",
            "please work on",
            "/work/shop",
            str(self.dir),
            "folder",
            "session",
        ):
            self.assertNotIn(leak, out)


class InstalledOnly(Contract):
    seeded = False

    def test_only_installed_folders_are_ever_printed(self):
        from tabstop.core import projects as tabstop_projects

        home = self.dir / "home"
        home.mkdir()
        self.env["CLAUDE_CONFIG_DIR"] = str(home)
        folders = {}
        for name in ("shop", "other"):
            folders[name] = self.dir / name
            (folders[name] / ".git").mkdir(parents=True)
        refs = {}
        for name, folder in folders.items():
            fake = FakeSession(
                self.root,
                f"{name}session",
                cwd=str(folder),
                folder=tabstop_projects.slug(str(folder)),
                at=RECENT,
            )
            refs[name] = fake.typed(f"pineapple in {name}")
            fake.ai(f"tabstop decided: pineapple todo in {name}")
        self.assertEqual(self.run_tabstop("install", str(folders["shop"])).returncode, 0)
        self.assertEqual([p["name"] for p in self.status("shop")["projects"]], ["shop"])
        self.assertEqual({h["project"] for h in self.search("pineapple")["results"]}, {"shop"})
        self.assertEqual([e["project"] for e in self.new()["events"]], ["shop"])
        for name in ("pineapple todo in other", "pineapple in other"):
            self.assertNotIn(
                name, json.dumps([self.status(), self.search("pineapple"), self.new()])
            )
        code, doc, _ = self.show(re.sub(r"[^a-z0-9]", "", refs["other"]))
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_id"))
        code, doc, _ = self.call("status", "--json", "--", "other")
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_project"))
        code, doc, _ = self.show(re.sub(r"[^a-z0-9]", "", refs["shop"]))
        self.assertEqual(code, 0)


class Subagents(Contract):
    def test_a_subagent_transcript_never_appears_anywhere(self):
        parent = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        parent.typed("please start a worker")
        parent.ai("tabstop state: delegated")
        agent = FakeSubagent(self.root, "shopsession", "workerone", cwd="/work/shop", at=RECENT)
        agent.meta_file()
        brief = agent.typed("zebra subagent brief")
        agent.ai("zebra subagent reply\ntabstop decided: zebra subagent todo")
        found = self.search("zebra")
        self.assertEqual((found["total"], found["results"], found["notes"]), (0, [], []))
        for doc in (self.status(), self.new()):
            self.assertNotIn("zebra", json.dumps(doc))
        ref = self.search("please")["results"][0]["id"]
        self.assertNotIn("zebra", json.dumps(self.show(ref)[1]))
        code, doc, _ = self.show(re.sub(r"[^a-z0-9]", "", brief))
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_id"))


class ToolOutput(Contract):
    def test_tool_output_is_not_searchable_or_shown(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        first = s.typed("please list the folder")
        s.tool("ls /work/shop")
        s.ai("listed it")
        self.assertIn("secret tool output", s.path.read_text())  # the positive control
        self.assertEqual(self.search("secret")["results"], [])
        s.ai("tabstop decided: note beside the tool output")
        self.assertNotIn("secret tool output", json.dumps(self.search("tool output")))
        doc = self.show(re.sub(r"[^a-z0-9]", "", first))[1]
        self.assertNotIn("secret tool output", json.dumps(doc))


class SubagentRuns(Contract):
    def test_a_test_run_of_a_subagent_is_not_shown(self):
        self.shop()
        self.add_run("shop", "pytest -q", "passed", RECENT - timedelta(hours=2), "r1")
        self.add_run("shop", "make secret-agent-job", "passed", RECENT - timedelta(hours=1), "r2")
        self.store(
            "UPDATE test_runs SET agent = 'workerone' WHERE command = 'make secret-agent-job'"
        )
        tests = [t["command"] for t in self.status("shop")["projects"][0]["tests"]]
        events = [e["text"] for e in self.new()["events"] if e["type"] == "test"]
        self.assertEqual((tests, events), (["pytest -q"], ["pytest -q passed"]))


class SearchShape(Contract):
    def test_a_hit_and_a_note(self):
        self.shop()
        doc = self.search("delivery fee")
        self.assertEqual(doc["total"], 1)
        hit = doc["results"][0]
        self.assertEqual((hit["project"], hit["who"]), ("shop", "ai"))
        self.assertIn("delivery fee", hit["snippet"])
        self.assertTrue(doc["notes"])
        self.assertEqual(doc["query"], "delivery fee")

    def test_a_hit_id_opens_in_show(self):
        self.shop()
        hit = self.search("delivery fee")["results"][0]
        code, doc, _ = self.show(hit["id"])
        self.assertEqual((code, doc["type"], doc["id"]), (0, "message", hit["id"]))
        self.assertEqual([m["who"] for m in doc["turn"]], ["you", "ai"])

    def test_a_typed_message_is_who_you(self):
        self.talk("shopsession", "/work/shop", "reply words", ai=True)
        self.assertEqual(self.search("please work")["results"][0]["who"], "you")


class SearchLimits(Contract):
    def test_twenty_hits_five_notes_and_the_full_total(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        for number in range(25):
            s.typed(f"pineapple message {number}")
        s.ai("\n".join(f"tabstop decided: pineapple todo {n}" for n in range(8)))
        doc = self.search("pineapple")
        self.assertEqual((len(doc["results"]), doc["total"], len(doc["notes"])), (20, 26, 5))


class SearchFlags(Contract):
    def test_scripts_flag_includes_script_sessions(self):
        s = FakeSession(self.root, "scriptsession", cwd="/work/shop", at=RECENT)
        s.typed("zebra from a script", origin="sdk")
        self.assertEqual(self.search("zebra")["results"], [])
        self.run_tabstop()
        doc = json.loads(self.run_tabstop("search", "--json", "--scripts", "--", "zebra").stdout)
        self.assertEqual([h["who"] for h in doc["results"]], ["script"])

    def test_full_flag_lifts_the_caps(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        for number in range(25):
            s.typed(f"pineapple message {number}")
        self.run_tabstop()
        doc = json.loads(self.run_tabstop("search", "--json", "--full", "--", "pineapple").stdout)
        self.assertEqual((len(doc["results"]), doc["total"]), (25, 25))


class SearchScope(Contract):
    def test_every_project_is_searched_from_any_folder(self):
        self.talk("firstsession", "/work/alpha", "tabstop state: a", ai=True)
        self.talk("secondsession", "/work/beta", "tabstop state: b")
        names = {h["project"] for h in self.search("please work")["results"]}
        self.assertEqual(names, {"alpha", "beta"})

    def test_script_sessions_are_excluded(self):
        s = FakeSession(self.root, "scriptsession", cwd="/work/shop", at=RECENT)
        s.typed("zebra from a script", origin="sdk")
        self.assertEqual(self.search("zebra")["results"], [])

    def test_a_hit_in_a_folder_ignored_afterwards_is_excluded(self):
        self.talk("othersession", self.real("other"), "mango in an ignored folder")
        self.assertEqual(self.search("mango")["total"], 1)  # it was read before the ignore
        self.run_tabstop("ignore", self.real("other"))
        self.assertEqual(self.search("mango")["results"], [])


class SearchErased(Contract):
    """A message can only be erased; a note can also be forgotten (SearchNotes)."""

    def test_an_erased_message_is_not_a_hit(self):
        self.shop()
        hit = self.search("delivery")["results"][0]["id"]
        self.assertEqual(self.show(hit)[0], 0)
        (stored,) = self.store("SELECT ref FROM event_rows WHERE text LIKE '%delivery fee of%'")[0]
        self.run_tabstop("erase", stored, "--yes")
        self.assertEqual(self.search("delivery")["results"], [])
        code, doc, _ = self.show(hit)
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_id"))

    def test_an_ignored_folder_makes_its_hit_unknown_to_show(self):
        self.shop(self.real("shop"))
        hit = self.search("delivery")["results"][0]["id"]
        self.assertEqual(self.show(hit)[0], 0)
        self.run_tabstop("ignore", self.real("shop"))
        code, doc, _ = self.show(hit)
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_id"))


class SearchNotes(Contract):
    def test_forgotten_erased_and_ignored_notes_leave_the_notes_list(self):
        self.shop()
        self.talk(
            "othersession", self.real("other"), "tabstop decided: pineapple in an ignored folder"
        )
        for number, word in enumerate(("one", "two", "three")):  # each in its own message
            self.talk(f"third{number}session", "/work/shop", f"tabstop decided: pineapple {word}")
        self.assertEqual(len(self.search("pineapple")["notes"]), 4)
        self.run_tabstop("forget", self.ref_of("shop", "decided", "pineapple one"), "--yes")
        self.run_tabstop("erase", self.ref_of("shop", "decided", "pineapple two"), "--yes")
        self.run_tabstop("ignore", self.real("other"))
        texts = [n["text"] for n in self.search("pineapple")["notes"]]
        self.assertEqual(texts, ["pineapple three"])


class SearchFullSize(Contract):
    def test_full_search_with_many_long_notes_stays_within_the_limit(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        for block in range(10):
            s.ai(
                "\n".join(
                    f"tabstop decided: pineapple {block:02d}{n:02d} " + "z" * 240 for n in range(50)
                )
            )
        self.run_tabstop()
        out = self.run_tabstop("search", "--json", "--full", "--", "pineapple").stdout
        self.assertLessEqual(len(out.encode()), 120 * 1024)
        self.assertGreater(len(json.loads(out)["notes"]), 100)


class SearchStopWords(Contract):
    def test_stop_words_are_ignored_as_in_the_text_search(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("red blue")
        self.assertEqual(self.search("red and blue")["total"], 1)


class SearchPartial(Contract):
    def test_a_message_holding_some_words_is_not_an_answer(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("apple only")
        s.typed("cherry only")
        s.typed("apple and cherry together")
        full = self.search("apple cherry")
        self.assertEqual([h["snippet"] for h in full["results"]], ["apple and cherry together"])
        self.assertEqual(full["total"], 1)
        self.talk(
            "nextsession",
            "/work/shop",
            "tabstop decided: apple note",
            "tabstop decided: apple cherry note",
        )
        doc = self.search("apple cherry")
        self.assertEqual(doc["total"], 2)
        self.assertEqual([n["text"] for n in doc["notes"]], ["apple cherry note"])
        self.assertEqual(self.search("apple plum")["results"], [])
        self.assertEqual(self.search("cherry plum")["notes"], [])


class SearchSnippet(Contract):
    def test_a_long_message_is_cut_around_the_match_under_240_bytes(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("start " + "filler " * 200 + "before needle after " + "more " * 200)
        snippet = self.search("needle")["results"][0]["snippet"]
        self.assertLessEqual(len(snippet.encode()), 240)
        self.assertIn("before needle after", snippet)
        self.assertNotIn("start", snippet)
        self.assertTrue(snippet.startswith("\u2026") and snippet.endswith("\u2026"), snippet)

    def test_the_snippet_centres_on_the_first_match(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed(
            "start " + "filler " * 100 + "first needle here " + "gap " * 200 + "second needle there"
        )
        snippet = self.search("needle")["results"][0]["snippet"]
        self.assertIn("first needle here", snippet)
        self.assertNotIn("second needle", snippet)

    def test_wide_characters_still_fit_the_byte_limit(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("日本語" * 300 + " needle " + "日本語" * 300)
        self.assertLessEqual(len(self.search("needle")["results"][0]["snippet"].encode()), 240)


class ShowMessage(Contract):
    def test_the_turn_with_who_and_time(self):
        self.shop()
        ref = self.search("delivery")["results"][0]["id"]
        doc = self.show(ref)[1]
        self.assertEqual(doc["project"], "shop")
        self.assertEqual(doc["turn"][0]["text"], "please work on shop")
        self.assertFalse(doc["truncated"])

    def test_the_printed_form_and_a_prefix_work_but_the_stored_form_does_not(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("pineapple", uuid="0c3e13a8-91d4-4d1a")
        self.assertEqual(self.show("0c3e13a891d44d1a")[0], 0)
        code, doc, _ = self.show("0c3e13")
        self.assertEqual((code, doc["id"]), (0, "0c3e13"))  # show.id echoes what was asked
        code, doc, _ = self.call("show", "--json", "--", "0c3e13a8-91d4-4d1a")
        self.assertEqual((code, doc["error"]["code"]), (2, "bad_request"))

    def test_a_script_message_is_who_script(self):
        s = FakeSession(self.root, "scriptsession", cwd="/work/shop", at=RECENT)
        ref = s.typed("zebra from a script", origin="sdk")
        s.ai("done")
        doc = self.show(re.sub(r"[^a-z0-9]", "", ref))[1]
        self.assertEqual(doc["turn"][0]["who"], "script")


class ShowLimits(Contract):
    def test_a_long_text_is_cut_to_two_thousand_bytes_and_says_so(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        first = s.typed("start " + "w" * 3000)
        doc = self.show(re.sub(r"[^a-z0-9]", "", first))[1]
        self.assertEqual(len(doc["turn"]), 1)
        self.assertTrue(doc["truncated"])
        self.assertLessEqual(len(doc["turn"][0]["text"].encode()), 2000)
        self.assertTrue(doc["turn"][0]["text"].endswith("..."))

    def test_a_long_turn_is_cut_to_sixteen_messages_and_says_so(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        first = s.typed("start")
        for number in range(20):
            s.queued(f"follow up {number}")
        doc = self.show(re.sub(r"[^a-z0-9]", "", first))[1]
        self.assertEqual(len(doc["turn"]), 16)
        self.assertTrue(doc["truncated"])
        self.assertEqual(doc["turn"][0]["text"], "start")

    def test_a_short_turn_is_not_truncated(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        first = s.typed("short")
        self.assertFalse(self.show(re.sub(r"[^a-z0-9]", "", first))[1]["truncated"])

    def test_only_show_text_keeps_its_newlines(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        ref = s.typed("line one\nline two")
        doc = self.show(re.sub(r"[^a-z0-9]", "", ref))[1]
        self.assertEqual(doc["turn"][0]["text"], "line one\nline two")


class ShowNote(Contract):
    def test_a_note_has_its_kind_and_history(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: fee is 30")
        old = self.ref_of("shop", "decided", "fee is 30")
        self.talk("nextsession", "/work/shop", f"tabstop decided: fee is 40, was: {old}")
        new = self.ref_of("shop", "decided", "fee is 40")
        doc = self.show(new)[1]
        self.assertEqual((doc["type"], doc["turn"]), ("note", []))
        self.assertEqual(doc["note"]["kind"], "decided")
        self.assertEqual([h["id"] for h in doc["note"]["history"]], [old])

    def test_history_is_cut_to_ten_and_says_so(self):
        self.talk("firstsession", "/work/shop", "tabstop decided: fee v00")
        last = self.ref_of("shop", "decided", "fee v00")
        for number in range(1, 13):
            self.talk(
                f"session{number:02d}x",
                "/work/shop",
                f"tabstop decided: fee v{number:02d}, was: {last}",
                at=RECENT + timedelta(minutes=number),
            )
            last = self.ref_of("shop", "decided", f"fee v{number:02d}")
        doc = self.show(last)[1]
        self.assertEqual(len(doc["note"]["history"]), 10)
        self.assertTrue(doc["truncated"])
        kept = [h["text"] for h in doc["note"]["history"]]
        self.assertEqual(kept, [f"fee v{n:02d}" for n in range(2, 12)])

    def test_a_long_note_and_a_long_history_item_are_cut_and_say_so(self):
        long = "é" * 1100  # two bytes each, so a cut must stop on a character boundary
        self.talk("firstsession", "/work/shop", f"tabstop decided: old {long}")
        old = self.ref_of("shop", "decided", "old")
        self.talk("nextsession", "/work/shop", f"tabstop decided: new {long}, was: {old}")
        doc = self.show(self.ref_of("shop", "decided", "new"))[1]
        note, past = doc["note"]["text"], doc["note"]["history"][0]["text"]
        for text, limit in ((note, 2000), (past, 400)):
            self.assertLessEqual(len(text.encode()), limit)
            self.assertTrue(text.endswith("..."))
            text.encode()  # a half character would have failed above
        self.assertTrue(doc["truncated"])

    def test_a_forgotten_or_erased_note_is_unknown(self):
        self.shop()
        one = self.ref_of("shop", "decided", "pdf")
        two = self.ref_of("shop", "rules", "standard")
        self.run_tabstop("forget", one, "--yes")
        self.run_tabstop("erase", two, "--yes")
        for ref in (one, two):
            code, doc, _ = self.show(ref)
            self.assertEqual((code, doc["error"]["code"]), (2, "unknown_id"))


class ShowMessageHidden(Contract):
    def test_an_erased_message_id_is_unknown(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        one = s.typed("pineapple one")
        printed = re.sub(r"[^a-z0-9]", "", one)
        self.assertEqual(self.show(printed)[0], 0)
        self.run_tabstop("erase", one, "--yes")
        code, doc, _ = self.show(printed)
        self.assertEqual((code, doc["error"]["code"]), (2, "unknown_id"))


class Ids(Contract):
    def test_a_message_id_is_the_stored_id_without_punctuation(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("pineapple", uuid="0c3e13a8-91d4-4d1a-bbd3:q0")
        self.assertEqual(self.search("pineapple")["results"][0]["id"], "0c3e13a891d44d1abbd3q0")

    def test_an_id_with_nothing_usable_left_is_left_out_and_counted(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("pineapple", uuid="s-1")
        s.typed("pineapple again", uuid="0c3e13a8-91d4-4d1a")
        doc = self.search("pineapple")
        self.assertEqual((doc["total"], len(doc["results"])), (2, 1))

    def test_two_stored_ids_that_print_alike_are_ambiguous_and_left_out_of_search(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("pineapple one", uuid="abcdef-12345")
        s.typed("pineapple two", uuid="abcde-f12345")
        code, doc, _ = self.show("abcdef12345")
        self.assertEqual((code, doc["error"]["code"]), (2, "ambiguous_id"))
        found = self.search("pineapple")
        self.assertEqual((found["total"], found["results"]), (2, []))

    def test_a_note_id_and_a_message_id_that_print_alike_are_ambiguous(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: pineapple todo")
        note = self.ref_of("shop", "decided", "pineapple")
        s = FakeSession(self.root, "othersession", cwd="/work/shop", at=RECENT)
        s.typed("pineapple said", uuid=note[:4] + "-" + note[4:])
        code, doc, _ = self.show(note)
        self.assertEqual((code, doc["error"]["code"]), (2, "ambiguous_id"))

    def test_an_item_whose_id_prints_like_a_message_is_left_out_and_reported(self):
        self.talk(
            "shopsession",
            "/work/shop",
            "tabstop decided: pineapple todo",
            "tabstop decided: kept todo",
        )
        note = self.ref_of("shop", "decided", "pineapple")
        s = FakeSession(self.root, "othersession", cwd="/work/shop", at=RECENT)
        s.typed("pineapple said", uuid=note[:4] + "-" + note[4:])
        project = self.status("shop")["projects"][0]
        self.assertEqual([i["text"] for i in project["decided"]], ["kept todo"])
        self.assertTrue([p for p in project["problems"] if "left out" in p])


class Cursor(Contract):
    def three(self):
        self.talk(
            "shopsession",
            "/work/shop",
            "tabstop decided: first item",
            "tabstop decided: second item",
            "tabstop decided: third, because",
        )

    def test_empty_store_bootstrap(self):
        self.assertEqual(self.store("SELECT COUNT(*) FROM note_rows"), [(0,)])
        doc = self.new()
        self.assertEqual((doc["events"], doc["reset"], doc["dropped"]), ([], False, 0))
        self.assertRegex(doc["cursor"], CURSOR)
        self.assertEqual(self.new(doc["cursor"])["cursor"], doc["cursor"])
        self.talk("shopsession", "/work/shop", "tabstop decided: first ever")
        self.assertEqual(
            [e["text"] for e in self.new(doc["cursor"])["events"]], ["decided: first ever"]
        )

    def test_a_first_call_then_a_later_call(self):
        self.three()
        first = self.new()
        self.assertEqual(len(first["events"]), 3)
        self.assertFalse(first["reset"])
        self.assertEqual(self.new(first["cursor"])["events"], [])
        self.talk("nextsession", "/work/shop", "tabstop decided: fourth item")
        later = self.new(first["cursor"])
        self.assertEqual([e["text"] for e in later["events"]], ["decided: fourth item"])
        self.assertNotEqual(later["cursor"], first["cursor"])

    def test_nothing_new_returns_the_same_cursor(self):
        self.three()
        first = self.new()
        again = self.new(first["cursor"])
        self.assertEqual(
            (again["events"], again["cursor"], again["reset"]), ([], first["cursor"], False)
        )

    def test_an_empty_first_call_cursor_still_sees_what_comes_after(self):
        self.shop(self.real("shop"))
        self.run_tabstop("ignore", self.real("shop"))
        start = self.new()
        self.ended(self.talk("nextsession", "/work/beta", "tabstop decided: brand new"))
        self.assertEqual(len(self.new(start["cursor"])["events"]), 1)

    def test_an_event_recorded_late_with_an_old_time_still_comes_after(self):
        self.three()
        first = self.new()
        self.talk(
            "oldsession",
            "/work/shop",
            "tabstop decided: written long ago",
            at=RECENT - timedelta(days=30),
        )
        events = self.new(first["cursor"])["events"]
        self.assertEqual([e["text"] for e in events], ["decided: written long ago"])

    def test_two_events_with_one_time_both_come_in_recorded_order(self):
        self.three()
        events = self.new()["events"]
        self.assertEqual(len({e["time"] for e in events}), 1)
        self.assertEqual(
            [e["text"] for e in events],
            ["decided: first item", "decided: second item", "decided: third, because"],
        )

    def test_an_event_forgotten_after_the_cursor_passed_it_never_appears(self):
        self.three()
        first = self.new()
        gone = self.ref_of("shop", "decided", "first item")
        self.run_tabstop("forget", gone, "--yes")
        self.talk("nextsession", "/work/shop", "tabstop decided: fourth item")
        later = self.new(first["cursor"])
        self.assertEqual([e["text"] for e in later["events"]], ["decided: fourth item"])
        fresh = self.new()
        self.assertNotIn("decided: first item", [e["text"] for e in fresh["events"]])
        self.assertEqual(len(fresh["events"]), 3)

    def test_the_only_new_event_forgotten_before_delivery_leaves_the_cursor_alone(self):
        self.three()
        first = self.new()
        self.talk("nextsession", "/work/shop", "tabstop decided: stored then forgotten")
        stored = self.ref_of("shop", "decided", "stored then forgotten")
        self.assertTrue(self.store("SELECT 1 FROM note_rows WHERE ref = ?", stored))
        self.run_tabstop("forget", stored, "--yes")
        later = self.new(first["cursor"])
        self.assertEqual((later["events"], later["cursor"]), ([], first["cursor"]))

    def test_an_event_erased_or_ignored_before_delivery_never_appears(self):
        self.three()
        first = self.new()
        self.talk("nextsession", "/work/shop", "tabstop decided: to be erased")
        self.talk("keptsession", "/work/shop", "tabstop decided: stays")
        self.talk("othersession", self.real("other"), "tabstop decided: in a later ignored folder")
        self.run_tabstop("erase", self.ref_of("shop", "decided", "to be erased"), "--yes")
        self.run_tabstop("ignore", self.real("other"))
        later = self.new(first["cursor"])
        self.assertEqual([e["text"] for e in later["events"]], ["decided: stays"])

    def test_a_cursor_of_another_store_resets(self):
        self.three()
        other = self.dir / "other.db"
        mine = self.db_path
        self.env["TABSTOP_DB"] = str(other)
        sqlite_copy = connection.connect(other)
        sqlite_copy.close()
        foreign = self.new()["cursor"]
        self.env["TABSTOP_DB"] = str(mine)
        doc = self.new(foreign)
        self.assertTrue(doc["reset"])
        self.assertEqual(len(doc["events"]), 3)

    def test_a_made_up_cursor_resets(self):
        self.three()
        for cursor in ("c1", "zzz", "c1.0.0", "c1.abc.x", "x" * 128, "c1.ffffffff.99999999"):
            doc = self.new(cursor)
            self.assertTrue(doc["reset"], cursor)
            self.assertEqual(len(doc["events"]), 3, cursor)

    def test_a_rebuilt_store_resets_every_older_cursor(self):
        self.three()
        first = self.new()["cursor"]
        db = connection.connect(self.db_path)
        store_reader.rebuild(db, self.root)
        db.close()
        doc = self.new(first)
        self.assertTrue(doc["reset"])
        self.assertEqual(len(doc["events"]), 3)
        self.assertFalse(self.new(doc["cursor"])["reset"])

    def test_a_cursor_ahead_of_the_store_resets(self):
        self.three()
        first = self.new()["cursor"]
        head, _ = first.rsplit(".", 1)
        doc = self.new(f"{head}.99999999")
        self.assertTrue(doc["reset"])

    def test_more_than_fifty_new_events_give_the_newest_fifty_and_the_count(self):
        self.three()
        first = self.new()
        self.talk(
            "bigsession", "/work/shop", *[f"tabstop decided: bulk {n:02d}" for n in range(60)]
        )
        doc = self.new(first["cursor"])
        self.assertEqual((len(doc["events"]), doc["dropped"]), (50, 10))
        self.assertEqual(doc["events"][-1]["text"], "decided: bulk 59")
        self.assertEqual(doc["events"][0]["text"], "decided: bulk 10")
        self.assertEqual(self.new(doc["cursor"])["events"], [])

    def test_a_first_call_with_many_events_gives_the_newest_fifty_and_no_dropped(self):
        self.talk(
            "bigsession", "/work/shop", *[f"tabstop decided: bulk {n:02d}" for n in range(60)]
        )
        doc = self.new()
        self.assertEqual((len(doc["events"]), doc["dropped"], doc["reset"]), (50, 0, False))
        self.assertEqual(
            [e["text"] for e in doc["events"]], [f"decided: bulk {n:02d}" for n in range(10, 60)]
        )

    def test_the_answer_depends_only_on_the_cursor_and_the_store(self):
        self.three()
        first = self.new()
        self.talk("nextsession", "/work/shop", "tabstop decided: fourth item")
        same = self.new(first["cursor"])
        copy = self.dir / "copy.db"
        original = sqlite3.connect(self.db_path)
        original.execute("PRAGMA wal_checkpoint(FULL)")
        original.execute("VACUUM INTO ?", (str(copy),))
        original.close()
        self.env["TABSTOP_DB"] = str(copy)
        self.assertEqual(self.new(first["cursor"]), same)

    def test_filtered_out_rows_do_not_move_the_cursor(self):
        self.three()
        first = self.new()
        self.run_tabstop("forget", self.ref_of("shop", "decided", "first item"), "--yes")
        self.talk("othersession", self.real("other"), "tabstop decided: hidden one")
        self.run_tabstop("ignore", self.real("other"))
        again = self.new(first["cursor"])
        self.assertEqual((again["events"], again["cursor"]), ([], first["cursor"]))

    def test_cursors_use_only_the_allowed_characters_and_fit(self):
        self.three()
        self.assertRegex(self.new()["cursor"], CURSOR)


class EventKinds(Contract):
    def test_a_note_has_its_kind_in_front(self):
        self.shop()
        events = self.new()["events"]
        self.assertEqual({e["type"] for e in events}, {"note"})
        texts = [e["text"] for e in events]
        self.assertIn("decided: add a pdf export", texts)
        self.assertIn("rule: use the standard library", texts)
        self.assertTrue(all(e["project"] == "shop" for e in events))

    def test_a_test_run_is_its_command_and_verdict(self):
        self.shop()
        self.add_run("shop", "pytest -q", "passed", RECENT - timedelta(hours=1))
        events = [e for e in self.new()["events"] if e["type"] == "test"]
        self.assertEqual([e["text"] for e in events], ["pytest -q passed"])

    def test_an_event_text_is_cut_to_120_bytes_with_dots(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: " + "word " * 60)
        text = self.new()["events"][0]["text"]
        self.assertLessEqual(len(text.encode()), 120)
        self.assertTrue(text.endswith("..."))

    def test_ignored_and_erased_items_never_appear(self):
        self.ended(self.shop())
        self.talk("othersession", self.real("other"), "tabstop decided: in an ignored folder")
        self.run_tabstop("ignore", self.real("other"))
        gone = self.ref_of("shop", "rules", "standard")
        self.run_tabstop("erase", gone, "--yes")
        texts = [e["text"] for e in self.new()["events"]]
        self.assertFalse([t for t in texts if "ignored folder" in t or "standard library" in t])


class EventIds(Contract):
    def test_a_note_event_id_is_the_note_id(self):
        self.shop()
        ids = {
            self.ref_of("shop", name, text)
            for name, text in (("decided", "pdf"), ("rules", "standard"))
        }
        notes = {e["id"] for e in self.new()["events"] if e["type"] == "note"}
        self.assertLessEqual(ids, notes)

    def test_a_test_event_id_is_t_and_its_eight_digit_number(self):
        self.shop()
        self.add_run("shop", "pytest -q", "passed", RECENT - timedelta(hours=1))
        (number,) = self.store("SELECT seq FROM test_runs")[0]
        events = [e for e in self.new()["events"] if e["type"] == "test"]
        self.assertEqual([e["id"] for e in events], [f"t{number:08d}"])


class NoCommitEvents(Contract):
    def test_commits_are_not_events_in_contract_1(self):
        folder = self.repo("shop", commits=3)
        self.talk("shopsession", str(folder), "tabstop state: here")
        self.assertNotIn("commit", {e["type"] for e in self.new()["events"]})


class Redaction(Contract):
    def check_clean(self, doc):
        text = json.dumps(doc)
        for secret in SECRETS.values():
            self.assertNotIn(secret, text)

    def test_an_item_text_with_a_token_becomes_the_marker_in_every_secret_shape(self):
        for name, secret in SECRETS.items():
            with self.subTest(name):
                self.talk(
                    f"{name}session", f"/work/{name}", f"tabstop decided: rotate {secret} now"
                )
                project = self.status(name)["projects"][0]
                self.assertEqual(project["decided"][0]["text"], "[redacted]")
                self.check_clean(project)
                events = self.new()["events"]
                self.assertIn("[redacted]", [e["text"] for e in events if e["project"] == name])

    def test_what_the_report_filter_catches_is_redacted_too(self):
        # none of these is one of the reader program's own last-line shapes
        for number, text in enumerate(
            (
                "".join(["api_", "key", "=", "abcdefgh", "12345"]),
                "".join(["sec", "ret", ": ", "abcdefgh", "ijk"]),
                "".join(["tok", "en", " = ", "01234", "56789"]),
            )
        ):
            self.talk(f"report{number}session", "/work/shop", f"tabstop decided: set {text} now")
        pending = [i["text"] for i in self.status("shop")["projects"][0]["decided"]]
        self.assertEqual(pending, ["[redacted]"] * 3)
        self.assertEqual([e["text"] for e in self.new()["events"]], ["[redacted]"] * 3)

    def test_a_decision_a_rule_and_a_state_are_redacted(self):
        self.talk(
            "shopsession",
            "/work/shop",
            f"tabstop state: key {GITHUB}",
            f"tabstop decided: use {AWS}, because",
            f"tabstop rule: never {GITHUB}",
        )
        project = self.status("shop")["projects"][0]
        self.assertEqual(project["stopped_at"]["text"], "[redacted]")
        self.assertEqual(project["decided"][0]["text"], "[redacted]")
        self.assertEqual(project["rules"][0]["text"], "[redacted]")

    def test_a_commit_subject_is_redacted(self):
        folder = self.repo("shop", commits=0)
        git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", f"add {GITHUB}"], check=True)
        self.talk("shopsession", str(folder), "tabstop state: here")
        subject = self.status("shop")["projects"][0]["commits"][0]["subject"]
        self.assertEqual(subject, "[redacted]")

    def test_a_branch_with_a_credential_shape_is_redacted(self):
        folder = self.repo("shop", commits=1)
        subprocess.run(
            ["git", "-C", str(folder), "checkout", "-q", "-b", f"feature-{GITHUB}"], check=True
        )
        self.talk("shopsession", str(folder), "tabstop state: here")
        self.assertEqual(self.status("shop")["projects"][0]["branch"], "[redacted]")

    def test_a_test_command_and_a_problem_are_redacted(self):
        self.talk("shopsession", "/work/shop", "tabstop state: here")
        self.add_run("shop", f"deploy {AWS}", "passed", RECENT - timedelta(hours=1))
        tests = self.status("shop")["projects"][0]["tests"]
        self.assertEqual([t["command"] for t in tests], ["[redacted]"])
        events = [e["text"] for e in self.new()["events"] if e["type"] == "test"]
        self.assertEqual(events, ["[redacted]"])
        self.talk("nextsession", "/work/shop", f"tabstop decided broken format {GITHUB}")
        problems = self.status("shop")["projects"][0]["problems"]
        self.assertIn("[redacted]", problems)
        self.check_clean(self.status("shop"))

    def test_a_project_name_is_redacted(self):
        self.talk("shopsession", f"/work/{GITHUB}", "tabstop state: here")
        self.assertEqual([p["name"] for p in self.status()["projects"]], ["[redacted]"])
        self.assertEqual([e["project"] for e in self.new()["events"]], ["[redacted]"])
        self.check_clean(self.status())
        self.check_clean(self.new())

    def test_a_hit_and_a_show_project_are_redacted(self):
        s = FakeSession(self.root, "shopsession", cwd=f"/work/{GITHUB}", at=RECENT)
        ref = s.typed("pineapple")
        hit = self.search("pineapple")["results"][0]
        self.assertEqual(hit["project"], "[redacted]")
        doc = self.show(re.sub(r"[^a-z0-9]", "", ref))[1]
        self.assertEqual(doc["project"], "[redacted]")
        self.check_clean(doc)

    def test_snippet_and_query_echo_are_redacted(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed(f"deploy with {GITHUB} today")
        doc = self.search("deploy")
        self.assertEqual(doc["results"][0]["snippet"], "[redacted]")
        self.check_clean(doc)
        echo = self.call("search", "--json", "--", f"{GITHUB} deploy")[1]
        self.assertEqual(echo["query"], "[redacted]")
        self.check_clean(echo)

    def test_message_note_and_history_text_in_show_are_redacted(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        ref = s.typed(f"my key is {GITHUB}")
        s.ai(f"the key {AWS} is stored")
        doc = self.show(re.sub(r"[^a-z0-9]", "", ref))[1]
        self.assertEqual([m["text"] for m in doc["turn"]], ["[redacted]", "[redacted]"])
        self.talk("nextsession", "/work/shop", f"tabstop decided: fee is 30 {GITHUB}")
        old = self.status("shop")["projects"][0]["decided"][0]["id"]
        self.talk("thirdsession", "/work/shop", f"tabstop decided: fee is 40, was: {old}")
        new = self.status("shop")["projects"][0]["decided"][0]["id"]
        note = self.show(new)[1]["note"]
        self.assertEqual(note["history"][0]["text"], "[redacted]")
        self.assertTrue(note["text"].startswith("fee is 40"))
        self.talk("fourthsession", "/work/shop", f"tabstop rule: key {GITHUB}")
        rule = self.status("shop")["projects"][0]["rules"][0]["id"]
        self.assertEqual(self.show(rule)[1]["note"]["text"], "[redacted]")
        self.check_clean(note)

    def test_an_error_message_is_redacted(self):
        self.shop()
        _, doc, _ = self.call("status", "--json", "--", GITHUB)
        self.assertIn("[redacted]", doc["error"]["message"])
        self.check_clean(doc)


class Structural(Contract):
    def test_an_event_with_an_unusable_id_is_dropped_and_counted(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: fine one")
        self.run_tabstop()  # reads the transcripts, as a hook would
        db = connection.connect(self.db_path)
        db.execute("UPDATE note_rows SET ref = 'o1' WHERE text = 'fine one'")
        db.close()
        doc = self.new()
        self.assertEqual(doc["events"], [])
        self.assertEqual(doc["dropped"], 1)

    def test_a_status_item_with_an_unusable_id_is_left_out_and_reported(self):
        self.talk(
            "shopsession", "/work/shop", "tabstop decided: fine one", "tabstop decided: fine two"
        )
        self.run_tabstop()  # reads the transcripts, as a hook would
        db = connection.connect(self.db_path)
        db.execute("UPDATE note_rows SET ref = 'o1' WHERE text = 'fine one'")
        db.close()
        project = self.status("shop")["projects"][0]
        self.assertEqual([i["text"] for i in project["decided"]], ["fine two"])
        self.assertTrue([p for p in project["problems"] if "left out" in p])

    def test_an_unparsable_time_drops_the_entry(self):
        self.talk(
            "shopsession", "/work/shop", "tabstop decided: fine one", "tabstop decided: fine two"
        )
        self.run_tabstop()  # reads the transcripts, as a hook would
        db = connection.connect(self.db_path)
        db.execute("UPDATE note_rows SET at = 'sometime' WHERE text = 'fine one'")
        db.close()
        self.assertEqual([e["text"] for e in self.new()["events"]], ["decided: fine two"])
        self.assertEqual(self.new()["dropped"], 1)


class Paths(Contract):
    def test_paths_in_notes_subjects_commands_and_problems_become_a_marker(self):
        folder = self.repo("shop", commits=0)
        git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(
            [*git, "commit", "-q", "--allow-empty", "-m", "edit /home/user/shop/app.py now"],
            check=True,
        )
        self.talk(
            "shopsession",
            str(folder),
            "tabstop state: working in /home/user/shop and ~/notes",
            "tabstop decided: fix C:\\Users\\ann\\x.py and and/or",
            "tabstop rule: never touch /etc/hosts",
            "tabstop decided: log=/home/user/private and (/home/user/other), because",
            "tabstop decided: see \\\\server\\private\\file.txt",
            f"tabstop decided: cred /home/user/{GITHUB}/x",
        )
        self.add_run("shop", "cd /home/user/shop && make", "passed", RECENT - timedelta(hours=1))
        project = self.status("shop")["projects"][0]
        self.assertEqual(project["stopped_at"]["text"], "working in [path] and [path]")
        texts = [i["text"] for i in project["decided"]]
        self.assertIn("fix [path] and and/or", texts)
        self.assertIn("see [path]", texts)
        self.assertIn("[redacted]", texts)
        self.assertEqual(project["rules"][0]["text"], "never touch [path]")
        self.assertIn("log=[path] and ([path]), because", texts)
        self.assertEqual(project["commits"][0]["subject"], "edit [path] now")
        self.assertEqual(project["tests"][0]["command"], "cd [path] && make")
        events = [e["text"] for e in self.new()["events"]]
        self.assertIn("rule: never touch [path]", events)
        self.assertIn("cd [path] && make passed", events)
        self.assertNotIn("/home/user/", json.dumps(self.search("touch")))

    def test_a_problem_is_path_free(self):
        self.talk(
            "shopsession",
            "/work/shop",
            "tabstop state: here",
            "tabstop decided broken /home/user/x format",
        )
        problems = self.status("shop")["projects"][0]["problems"]
        self.assertTrue(problems)
        self.assertNotIn("/home", json.dumps(problems))

    def test_the_query_echo_is_path_free_too(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("open the file")
        self.assertEqual(self.search("open /home/user/x")["query"], "open [path]")

    def test_message_text_keeps_a_path_but_not_the_home_folder(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        ref = s.typed("open /home/user/shop/app.py please")
        self.assertIn("~/shop/app.py", self.search("open")["results"][0]["snippet"])
        doc = self.show(re.sub(r"[^a-z0-9]", "", ref))[1]
        self.assertIn("~/shop/app.py", doc["turn"][0]["text"])

    def test_note_text_and_history_in_show_are_path_free(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: use /home/user/a")
        old = self.ref_of("shop", "decided", "use")
        self.talk("nextsession", "/work/shop", f"tabstop decided: use /home/user/b, was: {old}")
        note = self.show(self.status("shop")["projects"][0]["decided"][0]["id"])[1]["note"]
        self.assertNotIn("/home", json.dumps(note))

    def test_a_path_ends_at_the_first_space_and_the_words_after_it_stay(self):
        """The rule approved on 26 Nov: a path ends at the first whitespace, so the words the user
        typed after it stay, and no folder of it shows."""
        cases = {
            "/home/user/Private Documents/secrets.txt": "[path] Documents/secrets.txt",
            "/tmp/my notes.txt": "[path] notes.txt",
            "~/My Projects/x.py": "[path] Projects/x.py",
            "/home/me/My Projects/x.py": "[path] Projects/x.py",
            r"C:\Users\Ann\Private Documents\secret.txt": r"[path] Documents\secret.txt",
            r"\\server\share\Private Documents\secret.txt": r"[path] Documents\secret.txt",
            f"{HOME}/a/x.py and {HOME}/b/y.py": "[path] and [path]",
            "file:///home/me/My Projects/x.py": "file:[path] Projects/x.py",
            '"/home/me/My Projects/x.py"': '"[path] Projects/x.py"',
            "(/home/me/x.py),": "([path]),",
            "/srv/app/main.py.": "[path].",
        }
        for path, hidden in cases.items():
            self.assertEqual(ct.words(f"see {path} now", 400), f"see {hidden} now", path)
        self.talk(
            "shopsession",
            "/work/shop",
            "tabstop decided: read /home/me/My Projects/x.py now",
            r"tabstop decided: also C:\Users\Ann\Private Documents\secret.txt today",
        )
        texts = {i["text"] for i in self.status("shop")["projects"][0]["decided"]}
        self.assertEqual(
            texts, {"read [path] Projects/x.py now", r"also [path] Documents\secret.txt today"}
        )

    def test_a_home_folder_or_a_user_name_never_shows(self):
        """A user name is hidden with its home folder, a Windows one whole with its spaces. A
        Linux or macOS name is one word, so the words after a space there stay."""
        cases = {
            r"C:\Users\Jane Doe\Code\x.py": "[path]",
            f"C:{MAC}/Jane Doe/x.py": "[path]",
            r"C:\Users\John (Work)\x.py": "[path]",
            r"C:\Documents and Settings\Jane\x.py": "[path]",
            f"{HOME}/o'brien/x.py": "[path]",
            r"C:\Users\O'Brien\x.py": "[path]",
            "~jane/notes/x.py": "[path]",
            f"{HOME}/me": "[path]",
        }
        for path, hidden in cases.items():
            found = ct.words(f"see {path}, now", 400)
            self.assertEqual(found, f"see {hidden}, now", path)
            for name in ("Jane", "Doe", "John", "Work", "brien", "Brien", "jane", "me/"):
                self.assertNotIn(name, found.replace("now", ""), path)
        self.assertEqual(ct.words(f"see {MAC}/Jane Doe now", 400), "see [path] Doe now")
        self.assertEqual(ct.words(f"see {HOME}/Jane Doe, now", 400), "see [path] Doe, now")
        self.assertEqual(ct.words(f"fix {MAC}/Jane. Doe/x.py now", 400), "fix [path]. Doe/x.py now")
        self.assertEqual(ct.words(r"fix C:\Users\Jane. Doe\x.py now", 400), "fix [path] now")
        for name in ("Jane Mary Doe", "Ann Lee Mary Doe"):
            found = ct.words(f"see {MAC}/{name}/x.py now", 400)
            self.assertEqual(found, f"see [path] {name.split(' ', 1)[1]}/x.py now", name)
            found = ct.words(f"see C:\\Users\\{name}\\x.py now", 400)
            self.assertEqual(found, "see [path] now", name)
        found = ct.words(f"fix {HOME}/jane hello world/file.py now", 400)
        self.assertEqual(found, "fix [path] hello world/file.py now")
        self.talk(
            "shopsession",
            "/work/shop",
            f"tabstop decided: read {MAC}/Jane Doe/Code/x.py now",
            r"tabstop decided: also C:\Users\John (Work)\x.py today",
        )
        texts = {i["text"] for i in self.status("shop")["projects"][0]["decided"]}
        self.assertEqual(texts, {"read [path] Doe/Code/x.py now", "also [path] today"})

    def test_a_real_home_path_never_leaks_its_user_name(self):
        """Decided 26 Nov: a Linux or macOS user name has no space, so the one word after /home/ or
        /Users/ is the name and always hides. A word after a space is typed text and stays."""
        names = ("jdoe", "ann.lee", "ann_lee", "ann-lee", "a1", "_build", "jdoe$")
        shapes = (
            "{root}/{name}",
            "{root}/{name}/",
            "{root}/{name}/src/app.py",
            "{root}/{name}/.config/x.toml",
            "{root}/{name}/My Projects/x.py",
            "~{name}/notes/x.py",
        )
        wraps = ("see {} now", "see {}, now", "see ({}) now", 'see "{}" now', "see `{}`.", "{}")
        for root in (HOME, MAC, "/var/home"):
            for name in names:
                for shape in shapes:
                    path = shape.format(root=root, name=name)
                    for wrap in wraps:
                        found = ct.words(wrap.format(path), 400)
                        self.assertIn("[path]", found, path)
                        self.assertNotIn(name, found, (wrap, path))
        found = ct.words(f"see {MAC}/jdoe/My Projects/x.py now", 400)
        self.assertEqual(found, "see [path] Projects/x.py now")
        self.assertEqual(ct.words(f"see {MAC}/Jane Mary Doe now", 400), "see [path] Mary Doe now")

    def test_a_windows_user_name_hides_to_the_next_separator(self):
        """Decided 26 Nov: a Windows user name may hold spaces, so after a drive and Users the text
        hides up to the next slash or backslash, or to the end of the line when none follows."""
        cases = {
            r"see C:\Users\Jane Mary Doe now": "see [path]",
            r"see c:\users\Jane Mary Doe now": "see [path]",
            r"see C:\Users\Jane Mary Doe\proj\x.py now": "see [path] now",
            r"see c:\Users\Jane Mary Doe\proj\x.py, now": "see [path], now",
            f"see c:{MAC}/Jane Mary Doe/proj/x.py now": "see [path] now",
            r"fix C:\Users\Jane. Mary Doe now": "fix [path]",
            r"fix C:\Users\Jane Mary Ann Lee Doe\x.py now": "fix [path] now",
            r"see C:\Users\Jane\x.py now": "see [path] now",
            r"see C:\Users\. Jane Doe\x.py now": "see [path] now",
            r"see C:\Users\ Jane Mary Doe now": "see [path]",
        }
        for text, hidden in cases.items():
            found = ct.words(text, 400)
            self.assertEqual(found, hidden, text)
            for name in ("Jane", "Mary", "Doe", "proj"):
                self.assertNotIn(name, found, text)
        self.assertEqual(ct.words(f"see {MAC}/Jane Mary Doe now", 400), "see [path] Mary Doe now")

    def test_a_relative_looking_path_stays(self):
        self.talk(
            "shopsession", "/work/shop", "tabstop decided: edit src/app/main.py and prefix/srv/x"
        )
        self.assertEqual(
            self.status("shop")["projects"][0]["decided"][0]["text"],
            "edit src/app/main.py and prefix/srv/x",
        )


class ShowHidden(Contract):
    def successor(self):
        self.talk("firstsession", "/work/shop", "tabstop decided: fee is 30")
        old = self.ref_of("shop", "decided", "fee is 30")
        self.talk("nextsession", "/work/shop", f"tabstop decided: fee is 40, was: {old}")
        new = self.ref_of("shop", "decided", "fee is 40")
        before = self.show(new)[1]
        self.assertIn("fee is 30", json.dumps(before))
        self.assertFalse(before["truncated"])
        return old, new

    def test_a_forgotten_note_does_not_show_in_a_successors_history(self):
        old, new = self.successor()
        self.run_tabstop("forget", old, "--yes")
        doc = self.show(new)[1]
        self.assertNotIn("fee is 30", json.dumps(doc))
        self.assertTrue(doc["truncated"])

    def test_an_erased_note_does_not_show_in_a_successors_history(self):
        old, new = self.successor()
        self.run_tabstop("erase", old, "--yes")
        doc = self.show(new)[1]
        self.assertNotIn("fee is 30", json.dumps(doc))
        self.assertTrue(doc["truncated"])

    def test_a_forgotten_note_of_another_type_that_pointed_at_it_leaves_the_flag_false(self):
        old, _ = self.successor()
        self.talk("thirdsession", "/work/shop", f"tabstop rule: always ask first, was: {old}")
        rule = self.ref_of("shop", "rules", "always ask first")
        self.run_tabstop("forget", rule, "--yes")
        doc = self.show(old)[1]
        self.assertFalse(doc["truncated"])
        self.assertIn("fee is 40", json.dumps(doc))

    def test_a_forgotten_note_of_another_project_that_pointed_at_it_leaves_the_flag_false(self):
        old, _ = self.successor()
        self.talk("thirdsession", "/work/other", f"tabstop decided: fee is 50, was: {old}")
        other = self.ref_of("other", "decided", "fee is 50")
        self.run_tabstop("forget", other, "--yes")
        self.assertFalse(self.show(old)[1]["truncated"])

    def test_a_forgotten_replacer_of_the_same_type_still_sets_the_flag(self):
        old, new = self.successor()
        self.run_tabstop("forget", new, "--yes")
        self.assertTrue(self.show(old)[1]["truncated"])

    def turn(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        first = s.typed("pineapple question")
        mid = s.queued("queued follow up words")
        s.ai("final reply")
        ref = re.sub(r"[^a-z0-9]", "", first)
        before = self.show(ref)[1]
        self.assertEqual(len(before["turn"]), 3)
        self.assertFalse(before["truncated"])
        return ref, mid

    def test_an_erased_message_does_not_show_in_its_turn(self):
        ref, mid = self.turn()
        self.run_tabstop("erase", mid, "--yes")
        doc = self.show(ref)[1]
        self.assertNotIn("queued follow up words", json.dumps(doc))
        self.assertTrue(doc["truncated"])


class EmptyAfterCleaning(Contract):
    def test_a_note_with_only_control_characters_is_left_out_and_counted(self):
        self.talk(
            "shopsession", "/work/shop", "tabstop decided: \x07\x07", "tabstop decided: kept one"
        )
        project = self.status("shop")["projects"][0]
        self.assertEqual([i["text"] for i in project["decided"]], ["kept one"])
        doc = self.new()
        self.assertEqual([e["text"] for e in doc["events"]], ["decided: kept one"])
        self.assertEqual(doc["dropped"], 0)  # admission refused it, so it was never stored

    def test_a_show_message_with_only_control_characters_is_left_out_and_truncated(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        first = s.typed("pineapple question")
        s.ai("\x07")
        doc = self.show(re.sub(r"[^a-z0-9]", "", first))[1]
        self.assertEqual([m["text"] for m in doc["turn"]], ["pineapple question"])
        self.assertTrue(doc["truncated"])


class StructuralOutcomes(Contract):
    def test_dropped_counts_both_the_overflow_and_the_unusable_entries(self):
        self.talk("firstsession", "/work/shop", "tabstop decided: before")
        first = self.new()
        self.talk(
            "bigsession", "/work/shop", *[f"tabstop decided: bulk {n:02d}" for n in range(60)]
        )
        self.run_tabstop()  # reads the transcripts, as a hook would
        db = connection.connect(self.db_path)
        db.execute(
            "UPDATE note_rows SET ref = 'o' || position WHERE text IN ('bulk 58', 'bulk 59')"
        )
        db.close()
        doc = self.new(first["cursor"])
        self.assertEqual(len(doc["events"]), 50)
        self.assertEqual(doc["dropped"], 8 + 2)
        self.assertEqual(doc["events"][-1]["text"], "decided: bulk 57")

    def test_a_search_hit_with_an_unparsable_time_is_left_out_but_still_counted(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("pineapple one")
        s.typed("pineapple two")
        self.run_tabstop()  # reads the transcripts, as a hook would
        db = connection.connect(self.db_path)
        db.execute("UPDATE event_rows SET at = 'sometime' WHERE text = 'pineapple one'")
        db.close()
        doc = self.search("pineapple")
        self.assertEqual(doc["total"], 2)
        self.assertEqual(len(doc["results"]), 1)

    def test_a_show_turn_member_with_an_unparsable_time_is_left_out_and_truncated(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        first = s.typed("pineapple question")
        s.ai("a reply")
        self.run_tabstop()  # reads the transcripts, as a hook would
        db = connection.connect(self.db_path)
        db.execute("UPDATE event_rows SET at = 'sometime' WHERE text = 'a reply'")
        db.close()
        doc = self.show(re.sub(r"[^a-z0-9]", "", first))[1]
        self.assertEqual([m["text"] for m in doc["turn"]], ["pineapple question"])
        self.assertTrue(doc["truncated"])


class EdgeCases(Contract):
    def test_a_cursor_moves_past_an_unusable_entry_so_it_is_counted_once(self):
        self.talk(
            "firstsession", "/work/shop", "tabstop decided: fine one", "tabstop decided: broken one"
        )
        self.run_tabstop()  # reads the transcripts, as a hook would
        self.store("UPDATE note_rows SET at = 'sometime' WHERE text = 'broken one'")
        doc = self.new()
        self.assertEqual(
            ([e["text"] for e in doc["events"]], doc["dropped"]), (["decided: fine one"], 1)
        )
        again = self.new(doc["cursor"])
        self.assertEqual(
            (again["events"], again["dropped"], again["cursor"]), ([], 0, doc["cursor"])
        )

    def test_a_credential_cut_by_the_snippet_window_hides_the_whole_snippet(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        s.typed("needle " + "filler " * 40 + GITHUB[:-4] + " " + "x" * 200)
        self.assertEqual(self.search("needle")["results"][0]["snippet"], "[redacted]")

    def test_a_time_with_no_utc_form_drops_the_entry_not_the_call(self):
        self.talk(
            "shopsession", "/work/shop", "tabstop decided: odd one", "tabstop decided: fine one"
        )
        self.run_tabstop()  # reads the transcripts, as a hook would
        self.store("UPDATE note_rows SET at = '0001-01-01T00:00:00+01:00' WHERE text = 'odd one'")
        doc = self.new()
        self.assertEqual(
            ([e["text"] for e in doc["events"]], doc["dropped"]), (["decided: fine one"], 1)
        )

    def test_a_year_before_1000_is_still_four_digits(self):
        self.talk("shopsession", "/work/shop", "tabstop decided: ancient one")
        self.run_tabstop()  # reads the transcripts, as a hook would
        self.store("UPDATE note_rows SET at = '0999-06-01T12:00:00Z' WHERE text = 'ancient one'")
        project = self.status("shop")["projects"][0]
        self.assertEqual(project["decided"][0]["date"], "0999-06-01T12:00:00Z")

    def test_the_zero_time_drops_the_entry_because_the_connector_refuses_it(self):
        self.talk(
            "shopsession",
            "/work/shop",
            "tabstop decided: zero one",
            "tabstop decided: almost zero",
            "tabstop decided: fine one",
        )
        self.run_tabstop()  # reads the transcripts, as a hook would
        self.store("UPDATE note_rows SET at = '0001-01-01T00:00:00Z' WHERE text = 'zero one'")
        self.store(
            "UPDATE note_rows SET at = '0001-01-01T00:00:00.400Z' WHERE text = 'almost zero'"
        )
        doc = self.new()
        self.assertEqual(
            ([e["text"] for e in doc["events"]], doc["dropped"]), (["decided: fine one"], 2)
        )
        project = self.status("shop")["projects"][0]
        self.assertEqual([one["text"] for one in project["decided"]], ["fine one"])
        self.assertIn("2 entries were left out", project["problems"])

    def at(self, session, value):
        """Move every event of one session to a stored time, with its normalized key."""
        from tabstop.store.migrations import time_key

        self.store(
            "UPDATE event_rows SET at = ?, at_key = ? WHERE session = ?",
            value,
            time_key(value),
            session,
        )

    def test_the_fifty_projects_are_the_newest_as_moments_not_as_text(self):
        for number in range(49):
            self.talk(f"session{number:02d}x", f"/work/p{number:02d}", "tabstop state: here")
        self.talk("offsetsession", "/work/offset", "tabstop state: here")
        self.talk("zulusession", "/work/zulu", "tabstop state: here")
        self.run_tabstop()  # reads the transcripts, as a hook would
        for number in range(49):
            self.at(f"session{number:02d}x", "2026-01-01T00:30:00Z")
        self.at("offsetsession", "2026-01-01T01:00:00+02:00")  # 23:00 the day before
        self.at("zulusession", "2026-01-01T00:10:00Z")
        names = [project["name"] for project in self.status()["projects"]]
        self.assertEqual((len(names), "zulu" in names, "offset" in names), (50, True, False))
        self.assertEqual(names[-1], "zulu")

    def test_last_active_is_the_newest_moment_of_the_project(self):
        self.talk("shopsession", "/work/shop", "tabstop state: here")
        self.talk("othersession", "/work/shop", "tabstop decided: more")
        self.run_tabstop()  # reads the transcripts, as a hook would
        self.at("shopsession", "2026-01-01T03:00:00+05:00")  # 22:00 the day before
        self.at("othersession", "2026-01-01T00:20:00Z")
        project = self.status("shop")["projects"][0]
        self.assertEqual(project["last_active"], "2026-01-01T00:20:00Z")


class Budget(Contract):
    def test_status_stays_under_120_kib_by_dropping_the_oldest_projects(self):
        text = "x" * 380
        for number in range(50):
            lines = [f"tabstop decided: {number:02d} {n:02d} {text}" for n in range(20)]
            lines += [f"tabstop decided: {number:02d} {n:02d} {text}, because" for n in range(10)]
            self.talk(
                f"session{number:02d}x",
                f"/work/p{number:02d}",
                *lines,
                at=RECENT - timedelta(minutes=number),
            )
        self.run_tabstop()
        out = self.run_tabstop("status", "--json").stdout
        self.assertLessEqual(len(out.encode()), 120 * 1024)
        names = [p["name"] for p in json.loads(out)["projects"]]
        each = len(out.encode()) // len(names)
        self.assertGreater(
            len(out.encode()) + each, 120 * 1024
        )  # it dropped no more than it had to
        self.assertLess(len(names), 50)
        self.assertEqual(names, [f"p{n:02d}" for n in range(len(names))])


class Environment(Contract):
    def test_no_environment_value_is_printed(self):
        self.shop()
        self.env["DEPLOY_SENTINEL"] = "zone-sentinel-4711"
        ref = self.ref_of("shop", "decided", "pdf")
        out = ""
        for arguments in (
            ("status", "--json"),
            ("search", "--json", "--", "delivery"),
            ("show", "--json", "--", ref),
            ("whats-new", "--json"),
            ("status", "--json", "--", "nope"),
        ):
            found = self.run_tabstop(*arguments)
            out += found.stdout + found.stderr
        self.assertNotIn("zone-sentinel-4711", out)
        self.assertNotIn(str(self.dir), out)


class WorstCaseSize(Contract):
    def test_show_search_and_whats_new_stay_far_below_the_limit_with_wide_text(self):
        s = FakeSession(self.root, "shopsession", cwd="/work/shop", at=RECENT)
        first = s.typed("pineapple " + "\U0001f34d" * 800)
        for number in range(20):
            s.queued("\U0001f34d" * 800 + f" pineapple {number}")
        s.ai("\n".join(f"tabstop decided: {n:02d} " + "\U0001f34d" * 40 for n in range(60)))
        self.run_tabstop()
        show = self.run_tabstop("show", "--json", "--", re.sub(r"[^a-z0-9]", "", first)).stdout
        self.run_tabstop()
        found = self.run_tabstop("search", "--json", "--", "pineapple").stdout
        self.run_tabstop()
        new = self.run_tabstop("whats-new", "--json").stdout
        for out in (show, found, new):
            self.assertTrue(out.isascii())
            self.assertLessEqual(len(out.encode()), 120 * 1024)
        self.assertEqual(len(json.loads(show)["turn"]), 16)
        self.assertEqual(len(json.loads(found)["results"]), 20)
        self.assertEqual(len(json.loads(new)["events"]), 50)


class NoUserWrites(Contract):
    def files(self):
        """The bytes of the store and its write-ahead log, which a contract call must not change."""
        # -shm is SQLite's shared index of the log, which every reader updates, and a log that is
        # not there reads as an empty one, since a reader may leave an empty log behind
        found = {self.db_path.name: b"", self.db_path.name + "-wal": b""}
        for path in self.db_path.parent.glob(self.db_path.name + "*"):
            if path.suffix != ".lock" and not path.name.endswith("-shm"):
                found[path.name] = path.read_bytes()
        return found

    def test_a_contract_call_reads_no_transcript_and_changes_no_byte(self):
        self.shop()
        self.run_tabstop()  # the store holds the shop session, as hooks would have left it
        self.talk("latersession", "/work/shop", "tabstop decided: written after the last read")
        before = self.files()
        for arguments in (
            ("status", "--json"),
            ("status", "--json", "--", "shop"),
            ("search", "--json", "--", "written"),
            ("whats-new", "--json"),
        ):
            found = self.run_tabstop(*arguments)
            self.assertEqual(found.returncode, 0, (arguments, found.stdout))
            self.assertNotIn("written after the last read", found.stdout, arguments)
        self.assertEqual(self.files(), before)

    def test_the_contract_connection_refuses_every_write(self):
        """A contract call opens the store with an authorizer that refuses writes, so a code path
        that tried one would fail and not change the store."""
        self.shop()
        self.run_tabstop()
        before = self.files()
        db = connection.read_only(self.db_path)
        try:
            for sql in (
                "INSERT INTO meta (key, value) VALUES ('x', 1)",
                "UPDATE meta SET value = 2",
                "DELETE FROM meta",
                "CREATE TABLE t (x)",
                "CREATE INDEX meta_value ON meta (value)",
                "DROP INDEX events_ref",
                "ALTER TABLE meta ADD COLUMN y",
                "PRAGMA user_version = 1",
                "PRAGMA wal_checkpoint",
                "PRAGMA writable_schema = ON",
                "UPDATE sqlite_master SET sql = 'CREATE TABLE meta (x)' WHERE name = 'meta'",
                "UPDATE sqlite_schema SET sql = 'CREATE TABLE meta (x)' WHERE name = 'meta'",
                "ATTACH DATABASE 'sqlite_temp_master' AS aux",
                "ATTACH DATABASE ':memory:' AS aux",
                "VACUUM",
                "VACUUM INTO 'copy.db'",
            ):
                with self.assertRaises(sqlite3.DatabaseError, msg=sql):
                    db.execute(sql)
            db.execute("CREATE TEMP TABLE scratch AS SELECT 1 AS x")
            self.assertEqual(db.execute("SELECT x FROM scratch").fetchone()[0], 1)
            db.execute("CREATE TEMP TABLE listed AS SELECT value FROM json_each(?)", ("[7, 8]",))
            self.assertEqual(db.execute("SELECT SUM(value) FROM listed").fetchone()[0], 15)
            # a temporary trigger or view is the call's own, but what it does to the store is not
            db.execute(
                "CREATE TEMP TRIGGER carry AFTER INSERT ON scratch BEGIN "
                "INSERT INTO meta (key, value) VALUES ('carried', 1); END"
            )
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("INSERT INTO scratch VALUES (2)")
            db.execute("CREATE TEMP VIEW seen AS SELECT key FROM main.meta")
            db.execute(
                "CREATE TEMP TRIGGER unsee INSTEAD OF DELETE ON seen BEGIN "
                "DELETE FROM meta WHERE key = old.key; END"
            )
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("DELETE FROM seen")
        finally:
            db.close()
        self.assertEqual(self.files(), before)

    def test_the_schema_step_of_a_table_valued_function_is_not_a_write(self):
        """SQLite before 3.41 reports declaring json_each's table on first use as updates of
        main.sqlite_master, so the authorizer lets those through. A real change of the schema still
        needs a CREATE, DROP or ALTER action or writable_schema, which it refuses."""
        for column in ("type", "name", "tbl_name", "rootpage", "sql"):
            self.assertEqual(
                connection.reads_only(sqlite3.SQLITE_UPDATE, "sqlite_master", column, "main", None),
                sqlite3.SQLITE_OK,
            )
        for action, first in (
            (sqlite3.SQLITE_UPDATE, "meta"),
            (sqlite3.SQLITE_INSERT, "sqlite_master"),
            (sqlite3.SQLITE_DELETE, "sqlite_master"),
            (sqlite3.SQLITE_CREATE_TABLE, "t"),
            (sqlite3.SQLITE_CREATE_VTABLE, "t"),
        ):
            self.assertEqual(
                connection.reads_only(action, first, None, "main", None),
                sqlite3.SQLITE_DENY,
                (action, first),
            )

    @unittest.skipUnless(hasattr(sqlite3.Connection, "setconfig"), "needs Python 3.12")
    def test_a_call_never_checkpoints_a_log_another_process_left(self):
        """A process that ended without a checkpoint leaves committed pages in the write-ahead
        log. A contract call is then the last connection to close, and it must not move them."""
        self.shop()
        self.run_tabstop()
        raw = sqlite3.connect(self.db_path, isolation_level=None)
        raw.execute("PRAGMA wal_autocheckpoint = 0")
        raw.execute("INSERT INTO meta (key, value) VALUES ('left_in_the_log', 1)")
        raw.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        raw.close()
        before = self.files()
        self.assertTrue(before[self.db_path.name + "-wal"])
        self.assertEqual(self.call("status", "--json", read=False)[0], 0)
        self.assertEqual(self.files(), before)

    @unittest.skipUnless(hasattr(sqlite3.Connection, "setconfig"), "needs Python 3.12")
    def test_the_contract_connection_never_checkpoints_on_close(self):
        """A log another process writes after the call opened the store stays out of the file too,
        so the connection never checkpoints on close, whether a log was there or not."""
        self.shop()
        self.run_tabstop()
        for left in (False, True):
            wal = Path(f"{self.db_path}-wal")
            if left:
                raw = sqlite3.connect(self.db_path, isolation_level=None)
                raw.execute("PRAGMA wal_autocheckpoint = 0")
                raw.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('late', 1)")
                raw.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
                raw.close()
            self.assertEqual(wal.exists() and wal.stat().st_size > 0, left)
            db = connection.read_only(self.db_path)
            try:
                self.assertTrue(db.getconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE), left)
            finally:
                db.close()

    def test_a_store_an_older_tabstop_left_is_never_upgraded_by_a_call(self):
        """A copy of a 0.3.0 store, at schema 13, needs an upgrade. Every contract call refuses it
        with not_ready and the way to upgrade it, and changes no byte of it."""
        self.shop()
        self.run_tabstop()
        ref = self.ref_of("shop", "decided", "pdf")
        cursor = self.new()["cursor"]
        raw = sqlite3.connect(self.db_path)
        for column in ("active_ms", "turn_at", "turn_last"):
            raw.execute(f"ALTER TABLE agent_runs DROP COLUMN {column}")
        raw.execute("DELETE FROM meta WHERE key IN ('relist_14', 'store_id')")
        raw.execute("PRAGMA user_version = 13")
        raw.commit()
        raw.close()
        before = self.files()
        for arguments in (
            ("status", "--json"),
            ("status", "--json", "--", "shop"),
            ("search", "--json", "--", "delivery"),
            ("show", "--json", "--", ref),
            ("whats-new", "--json"),
            ("whats-new", "--json", "--since", cursor),
        ):
            code, doc, _ = self.call(*arguments, read=False)
            self.assertEqual((code, doc["error"]["code"]), (3, "not_ready"), arguments)
            self.assertEqual(doc["error"]["message"], UPGRADE, arguments)
        self.assertEqual(self.files(), before)
        self.run_tabstop()  # any plain command upgrades it
        self.assertEqual(self.call("status", "--json", read=False)[0], 0)

    def test_a_store_without_its_number_keeps_one_cursor_and_gets_no_number(self):
        self.shop()
        self.run_tabstop()
        self.store("DELETE FROM meta WHERE key = 'store_id'")
        first = json.loads(self.run_tabstop("whats-new", "--json").stdout)
        again = json.loads(
            self.run_tabstop("whats-new", "--json", "--since", first["cursor"]).stdout
        )
        self.assertEqual((again["reset"], again["cursor"]), (False, first["cursor"]))
        self.assertEqual(self.store("SELECT value FROM meta WHERE key = 'store_id'"), [])

    def test_a_cursor_from_before_the_store_had_its_number_carries_on(self):
        """A plain command gives the store its number after a client took a cursor. The next call
        with that cursor carries on from it and does not start over."""
        self.shop()
        self.run_tabstop()
        self.store("DELETE FROM meta WHERE key = 'store_id'")
        first = self.call("whats-new", "--json", read=False)[1]
        self.talk("latersession", "/work/shop", "tabstop decided: written after the first cursor")
        self.run_tabstop()  # reads the new session and gives the store its number
        self.assertTrue(self.store("SELECT value FROM meta WHERE key = 'store_id'"))
        later = self.call("whats-new", "--json", "--since", first["cursor"], read=False)[1]
        self.assertEqual((later["reset"], later["dropped"]), (False, 0))
        self.assertEqual(
            [e["text"] for e in later["events"]], ["decided: written after the first cursor"]
        )
        again = self.call("whats-new", "--json", "--since", later["cursor"], read=False)[1]
        self.assertEqual((again["reset"], again["events"]), (False, []))

    def test_a_cursor_from_before_the_store_id_comes_back_unchanged(self):
        """Nothing new after a plain command gives the store its number: the same cursor back."""
        self.shop()
        self.run_tabstop()
        self.store("DELETE FROM meta WHERE key = 'store_id'")
        first = self.call("whats-new", "--json", read=False)[1]
        self.run_tabstop()  # gives the store its number and reads nothing new
        self.assertTrue(self.store("SELECT value FROM meta WHERE key = 'store_id'"))
        later = self.call("whats-new", "--json", "--since", first["cursor"], read=False)[1]
        self.assertEqual((later["reset"], later["events"]), (False, []))
        self.assertEqual(later["cursor"], first["cursor"])

    def test_no_call_records_an_action_or_saves_a_report(self):
        self.shop()
        ref = self.ref_of("shop", "decided", "pdf")
        before = (
            self.store("SELECT COUNT(*) FROM actions"),
            self.store("SELECT COUNT(*) FROM reports"),
        )
        self.status()
        self.status("shop")
        self.search("delivery")
        self.show(ref)
        self.new()
        self.assertEqual(
            (
                self.store("SELECT COUNT(*) FROM actions"),
                self.store("SELECT COUNT(*) FROM reports"),
            ),
            before,
        )

    def test_no_call_starts_a_model_or_waits_for_an_answer(self):
        self.shop()
        marker = self.dir / "model-ran"
        stubs = self.dir / "stubs"
        stubs.mkdir()
        for name in ("claude", "codex"):
            (stubs / name).write_text(f"#!/bin/sh\ntouch {marker}\n")
            (stubs / name).chmod(0o755)
        self.env["PATH"] = f"{stubs}:{self.env['PATH']}"
        ref = self.ref_of("shop", "decided", "pdf")
        cursor = self.new()["cursor"]
        for arguments in (
            ("status", "--json"),
            ("status", "--json", "--", "shop"),
            ("search", "--json", "--", "delivery"),
            ("show", "--json", "--", ref),
            ("whats-new", "--json"),
            ("whats-new", "--json", "--since", cursor),
        ):
            # stdin stays open and silent: a command that asked a question would wait here
            with (self.dir / "out").open("w") as out, (self.dir / "err").open("w") as err:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        str(Path(__file__).resolve().parent.parent / "tabstop.py"),
                        *arguments,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=out,
                    stderr=err,
                    env=self.env,
                )
                self.addCleanup(process.stdin.close)
                try:
                    code = process.wait(timeout=10)  # the reader program's own deadline
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    self.fail(f"{arguments} waited for input")
            self.assertEqual(code, 0, (self.dir / "err").read_text())
        self.assertFalse(marker.exists())

    def test_the_store_id_is_stable_across_calls(self):
        self.shop()
        self.new()
        one = self.store("SELECT value FROM meta WHERE key = 'store_id'")
        self.new()
        self.assertEqual(self.store("SELECT value FROM meta WHERE key = 'store_id'"), one)
        self.assertTrue(one)


class RichShape(Contract):
    def test_the_fuller_object_stays_behind_rich(self):
        self.shop()
        wanted = {
            "status": {
                "version",
                "project",
                "folder",
                "store",
                "problems",
                "activity",
                "messages",
                "commits",
                "tests",
                "proof",
                "state",
                "decisions",
                "rules",
            },
            "search": {
                "version",
                "query",
                "range",
                "more",
                "results",
                "words",
                "dropped",
                "mode",
                "notes",
            },
        }
        for arguments in (("status", "shop"), ("search", "delivery")):
            data = json.loads(self.run_tabstop(*arguments, "--json", "--rich").stdout)
            self.assertLessEqual(wanted[arguments[0]], set(data))
            self.assertEqual(data["version"], 1)
            self.assertNotIn("contract", data)
        (stored,) = self.store("SELECT ref FROM event_rows WHERE text LIKE 'please work%'")[0]
        data = json.loads(self.run_tabstop("show", stored, "--json", "--rich").stdout)
        self.assertLessEqual(
            {"version", "id", "short_id", "project", "at", "session", "resume", "messages"},
            set(data),
        )

    def test_rich_needs_json(self):
        self.shop()
        self.assertEqual(self.run_tabstop("status", "shop", "--rich").returncode, 2)


if __name__ == "__main__":
    unittest.main()


# Every object of contract 2 and the type of each of its fields, as the reader program's Go structs
# declare them (its own contract file). "list:x" is a list of x, "object:x" an x, "null:x"
# an x or null. A change here is a change of contract, so it means a new contract number.
FIELDS = {
    "status": {"contract": int, "kind": str, "as_of": str, "projects": "list:project"},
    "project": {
        "name": str,
        "branch": str,
        "last_active": str,
        "stopped_at": "null:item",
        "decided": "list:item",
        "rules": "list:item",
        "commits": "list:commit",
        "tests": "list:test",
        "problems": "list:str",
    },
    "item": {"id": str, "date": str, "text": str},
    "commit": {"sha": str, "subject": str, "date": str},
    "test": {"command": str, "verdict": str, "evidence": str, "date": str},
    "search": {
        "contract": int,
        "kind": str,
        "query": str,
        "total": int,
        "results": "list:hit",
        "notes": "list:item",
    },
    "hit": {"id": str, "project": str, "who": str, "time": str, "snippet": str},
    "show": {
        "contract": int,
        "kind": str,
        "id": str,
        "project": str,
        "type": str,
        "turn": "list:message",
        "note": "null:note",
        "truncated": bool,
    },
    "message": {"who": str, "time": str, "text": str},
    "note": {"kind": str, "text": str, "history": "list:item"},
    "whats_new": {
        "contract": int,
        "kind": str,
        "cursor": str,
        "reset": bool,
        "dropped": int,
        "events": "list:event",
    },
    "event": {"id": str, "time": str, "project": str, "type": str, "text": str},
    "error": {"contract": int, "kind": str, "error": "object:error_body"},
    "error_body": {"code": str, "message": str},
}


class ContractFields(Contract):
    """Fails when a field the reader program decodes is added, removed, renamed or changes type."""

    def shape(self, value, name, seen):
        """Check one object against FIELDS and note every object name it held."""
        self.assertIs(type(value), dict, name)
        self.assertEqual(sorted(value), sorted(FIELDS[name]), name)
        seen.add(name)
        for field, want in FIELDS[name].items():
            got = value[field]
            if not isinstance(want, str):
                self.assertIs(type(got), want, (name, field))
                continue
            how, inner = want.split(":")
            if how == "null" and got is None:
                continue
            if how in ("null", "object"):
                self.shape(got, inner, seen)
                continue
            self.assertIs(type(got), list, (name, field))
            for one in got:
                if inner == "str":
                    self.assertIs(type(one), str, (name, field))
                else:
                    self.shape(one, inner, seen)

    def test_the_golden_documents_have_exactly_these_fields(self):
        folder = Path(__file__).resolve().parent / "fixtures" / "contract"
        seen = set()
        for file, name in (
            ("status.json", "status"),
            ("search.json", "search"),
            ("show.json", "show"),
            ("show_note.json", "show"),
            ("whats_new.json", "whats_new"),
            ("error.json", "error"),
        ):
            doc = json.loads((folder / file).read_text())
            self.assertEqual(doc["kind"], name, file)
            self.shape(doc, name, seen)
        self.assertEqual(seen, set(FIELDS))


class InitMoments(Contract):
    """An init import is an authorized event too, so its time counts as a moment."""

    def setUp(self):
        super().setUp()
        folder = self.dir / "fakeclaude"
        folder.mkdir()
        fake = folder / "claude"
        fake.write_text("#!/bin/sh\ncat > /dev/null\nprintf 'tabstop decided: write docs\\n'\n")
        fake.chmod(0o755)
        self.env.update(PATH=f"{folder}:{self.env['PATH']}")
