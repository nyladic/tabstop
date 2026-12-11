"""The workflows stay safe for outside pull requests. No workflow uses pull_request_target, every
action is pinned to a full commit, a write permission appears only where it is listed here, and
the one secret is read by the one step that asks Claude. Files are read as text, since the
standard library has no YAML parser, and each job block is cut out by its two-space name line."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import re
import unittest
from pathlib import Path

FLOWS = Path(__file__).resolve().parent.parent / ".github/workflows"
FILES = {p.name: p.read_text() for p in sorted(FLOWS.glob("*.yml"))}

# (workflow, job) pairs that may hold a write permission, and which write.
WRITERS = {
    ("ai-review.yml", "review"): {"pull-requests", "issues"},
    ("release.yml", "pull-request"): {"contents", "pull-requests"},
    ("release.yml", "tag"): {"contents"},
    ("release.yml", "mark-failed"): {"contents"},
    ("release.yml", "ready"): {"actions", "contents", "statuses"},
    ("publish.yml", "publish"): {"id-token"},
    ("publish.yml", "report"): {"contents"},
    ("codeql.yml", "analyze"): {"security-events"},
}


def code(text: str) -> str:
    """The file without comment lines, so a comment may name what the file avoids."""
    return "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("#"))


def jobs(text: str) -> dict[str, str]:
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([\w-]+):\n", body)
    return dict(zip(parts[1::2], parts[2::2]))


def writes(block: str) -> set[str]:
    return set(re.findall(r"(?m)^\s+([\w-]+): write\s*$", block))


class Triggers(unittest.TestCase):
    def test_there_are_workflows_to_check(self):
        self.assertIn("ai-review.yml", FILES)
        self.assertIn("intake-facts.yml", FILES)

    def test_no_workflow_uses_pull_request_target(self):
        for name, text in FILES.items():
            self.assertNotIn("pull_request_target", code(text), name)

    def test_the_privileged_workflow_starts_only_after_intake_and_is_gated(self):
        text = FILES["ai-review.yml"]
        head = text.split("\njobs:\n", 1)[0]
        self.assertRegex(head, r"(?s)workflow_run:\s+workflows: \[intake\]\s+types: \[completed\]")
        self.assertNotIn("pull_request:", head.split("on:", 1)[1])
        self.assertRegex(jobs(text)["review"], r"(?m)^    environment: ai-review$")

    def test_only_the_gated_workflow_listens_to_workflow_run(self):
        for name, text in FILES.items():
            if name != "ai-review.yml":
                self.assertNotIn("workflow_run", code(text), name)


class Pinning(unittest.TestCase):
    def test_every_action_is_pinned_to_a_full_commit(self):
        for name, text in FILES.items():
            for use in re.findall(r"(?m)^\s*(?:- )?uses: (\S+)", code(text)):
                if use.startswith("./"):
                    continue
                self.assertRegex(use, r"^[\w./-]+@[0-9a-f]{40}$", f"{name}: {use}")

    def test_every_pin_names_its_release_in_a_comment(self):
        for name, text in FILES.items():
            for line in code(text).split("\n"):
                if re.search(r"\buses: \S+@", line):
                    self.assertRegex(line, r"# v\d+(\.\d+)*$", f"{name}: {line.strip()}")


class Permissions(unittest.TestCase):
    def test_every_workflow_defaults_to_read_only(self):
        for name, text in FILES.items():
            top = text.split("\njobs:\n", 1)[0]
            self.assertRegex(top, r"(?m)^permissions:\n  contents: read$", name)
            self.assertEqual(writes(top), set(), name)

    def test_write_permissions_appear_only_in_the_listed_jobs(self):
        for name, text in FILES.items():
            for job, block in jobs(text).items():
                self.assertEqual(writes(block), WRITERS.get((name, job), set()), f"{name}:{job}")

    def test_the_intake_facts_job_cannot_write(self):
        block = jobs(FILES["intake-facts.yml"])["facts"]
        self.assertEqual(writes(block), set())
        self.assertNotIn("secrets.", block)

    def test_no_run_step_reads_text_the_pull_request_wrote(self):
        risky = (
            r"github\.event\.(pull_request|issue|comment|head_commit|review|workflow_run)"
            r"\.[\w.]*(title|body|ref|name|message|label|email)"
        )
        for name, text in FILES.items():
            for block in re.findall(r"(?ms)^\s+run: (.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", code(text)):
                self.assertIsNone(re.search(risky, block), f"{name}: {block[:60]}")


class Gate(unittest.TestCase):
    def test_the_gated_job_never_checks_out_the_pull_request(self):
        block = jobs(FILES["ai-review.yml"])["review"]
        self.assertNotIn(
            "head_sha", block.split("uses: actions/checkout", 1)[1].split("- name:", 1)[0]
        )
        self.assertIn("ref: ${{ github.event.repository.default_branch }}", block)
        self.assertIn("persist-credentials: false", block)

    def test_the_only_secret_is_read_by_the_step_that_asks_claude(self):
        for name, text in FILES.items():
            if name == "release.yml":
                continue
            found = [m.start() for m in re.finditer(r"secrets\.", code(text))]
            if name != "ai-review.yml":
                self.assertEqual(found, [], name)
        text = FILES["ai-review.yml"]
        self.assertEqual(len(re.findall(r"secrets\.", code(text))), 1)
        step = text.split("- name: Ask Claude, with no tools", 1)[1].split("- name:", 1)[0]
        self.assertIn("ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}", step)
        self.assertIn("intake_review.py review", step)

    def test_the_job_runs_scripts_from_the_default_branch_checkout(self):
        for line in re.findall(r"(?m)run: (.*)", FILES["ai-review.yml"]):
            self.assertRegex(line, r"^python3 (scripts|\.github/intake)/intake_review\.py ")

    def test_the_review_job_has_a_timeout_so_a_wait_cannot_run_up_minutes(self):
        self.assertRegex(jobs(FILES["ai-review.yml"])["review"], r"(?m)^    timeout-minutes: \d+$")


class Hardening(unittest.TestCase):
    def test_every_linux_job_starts_with_harden_runner_in_audit_mode(self):
        for name, text in FILES.items():
            for job, block in jobs(text).items():
                runs = re.search(r"(?m)^    runs-on: (.*)$", block).group(1)
                if runs.startswith(("windows", "macos")):
                    continue
                first = re.split(r"(?m)^      - ", block.split("    steps:\n", 1)[1])[1]
                self.assertIn("step-security/harden-runner@", first, f"{name}:{job}")
                self.assertIn("egress-policy: audit", first, f"{name}:{job}")

    def test_every_job_has_a_timeout(self):
        for name, text in FILES.items():
            for job, block in jobs(text).items():
                self.assertRegex(block, r"(?m)^    timeout-minutes: \d+$", f"{name}:{job}")


if __name__ == "__main__":
    unittest.main()
