"""What leaves the machine in a bundle: one test over a store seeded with fake secrets, home
paths and names, in compact, mixed, nested and repeated shapes ."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401


import json

from fakesync import Age
from synckit import PASSPHRASE, SyncCase

# built from parts at run time, so no secret-shaped literal sits in the source (L15)
KEY = "pass" + "word"
SECRET_A = "hunter" + "2hunter2xyz"
TOKEN = "gh" + "p_" + "abcdefghijklmnopqrstuvwxyz0123456789"
AWS = "AK" + "IA" + "IOSFODNN7EXAMPLE"
ACCOUNT = "realaccount" + "name"
HOME_PATH = "/home/" + ACCOUNT + "/work/app"
MESSAGE = "my private message about " + "zebra" + "crossing"
TASK = "spawn prompt " + "quokka" + "plan"


class Privacy(SyncCase):
    def test_every_sink_over_a_seeded_store(self):
        self.a.say(
            self.shop_a,
            f"Done.\ntabstop decided: set {KEY}={SECRET_A} then {TOKEN} in {HOME_PATH}/.env\n"
            f"tabstop state: key={AWS};{KEY}={SECRET_A};x={TOKEN} twice {AWS} {AWS}\n"
            "tabstop rule: the password policy and the token count stay as written, "
            "see /homepage/user",
        )
        self.a.say(self.shop_a, MESSAGE)
        self.a.read()
        self.a.run("todo", "add", f"rotate {KEY}={SECRET_A} in {HOME_PATH}", cwd=self.shop_a)
        db = self.a.db_path
        import sqlite3

        raw = sqlite3.connect(db)
        raw.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, source,"
            " cwd, root) SELECT project, 's', 'r1', 'e', at, ?, 'failed', 't', ?, ? FROM note_rows"
            " LIMIT 1",
            (f"curl -H 'Authorization: Bearer {TOKEN}' {HOME_PATH}", HOME_PATH, HOME_PATH),
        )
        raw.execute(
            "INSERT INTO agent_runs (run_id, tool, session, kind, task, project, cwd) SELECT 'a1',"
            " 'claude', 's', 'subagent', ?, project, ? FROM note_rows LIMIT 1",
            (TASK, HOME_PATH),
        )
        raw.commit()
        raw.close()
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        out = self.a.dir / "o.tsb"
        done = self.a.run("export", "shop", "-o", str(out), "--passphrase-file", str(pass_file))
        self.assertRan(done)
        body = Age().decrypt(out.read_bytes(), PASSPHRASE).decode()
        for leaked in (SECRET_A, TOKEN, AWS, ACCOUNT, HOME_PATH, MESSAGE, TASK, "quokka"):
            self.assertNotIn(leaked, body)
        for never in (
            '"cwd"',
            '"root"',
            '"inode"',
            '"read_to"',
            '"byte"',
            '"command"',
            '"task"',
            "agent_runs",
            "test_runs",
            "transcript",
        ):
            self.assertNotIn(never, body)
        items = json.loads(body)["items"]
        texts = " ".join(item.get("text", "") for item in items)
        self.assertIn("the password policy and the token count stay as written", texts)
        self.assertIn("/homepage/user", texts)
        self.assertIn("redacted", texts.lower())
        self.assertEqual(self.a.digest(), self.a.digest())
