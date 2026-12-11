"""The release workflow tags only when the release pull request itself is merged. A push to main,
whatever its commit title says, never tags. The file is read as text, since the standard library
has no YAML parser, and each job block is cut out by its two-space name line."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import re
import unittest
from pathlib import Path

TEXT = (Path(__file__).resolve().parent.parent / ".github/workflows/release.yml").read_text()


def job(name: str) -> str:
    found = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [\w-]+:\n|\Z)", TEXT)
    assert found, name
    return found.group(1)


def condition(block: str) -> str:
    found = re.search(r"(?ms)^    if: (.*?)(?=^    [a-z-]+:)", block)
    assert found, "no if"
    return re.sub(r"\s+", " ", found.group(1).replace(">-", "")).strip()


class Triggers(unittest.TestCase):
    def test_it_listens_to_pushes_to_main_and_closed_pull_requests_into_main(self):
        on = TEXT.split("permissions:", 1)[0]
        self.assertRegex(on, r"(?s)push:\s+branches: \[main\]")
        self.assertRegex(on, r"(?s)pull_request:\s+types: \[closed\]\s+branches: \[main\]")

    def test_the_tag_job_needs_the_merged_release_pull_request(self):
        when = condition(job("tag"))
        for need in (
            "github.event_name == 'pull_request'",
            "github.event.pull_request.merged == true",
            "github.event.pull_request.base.ref == 'main'",
            "github.event.pull_request.head.ref == 'release/next'",
            "github.event.pull_request.head.repo.full_name == github.repository",
        ):
            self.assertIn(need, when)
        self.assertNotIn("head_commit", when)
        self.assertNotIn("push", when)

    def test_the_release_branch_is_the_one_the_prepare_job_creates(self):
        self.assertIn("git switch -C release/next", job("pull-request"))
        self.assertIn("--head release/next", job("pull-request"))

    def test_no_job_decides_from_a_commit_title(self):
        self.assertNotIn("head_commit", TEXT)
        self.assertNotIn("startsWith(", TEXT)

    def test_the_prepare_job_runs_on_pushes_only_and_skips_the_release_merge(self):
        block = job("pull-request")
        self.assertEqual(condition(block), "${{ github.event_name == 'push' }}")
        self.assertIn("/commits/${GITHUB_SHA}/pulls", block)
        self.assertIn("grep -qx 'release/next'", block)
        self.assertLess(block.index("grep -qx"), block.index("release.py next"))

    def test_the_prepare_job_waits_while_a_merged_release_has_no_tag(self):
        block = job("pull-request")
        self.assertIn("--state merged", block)
        self.assertIn("--head release/next", block)
        self.assertIn("git show", block)  # the version comes from the merge commit, not its title
        self.assertIn("gh release view", block)
        self.assertLess(block.index("--state merged"), block.index("release.py next"))
        self.assertLess(block.index("gh release view"), block.index("release.py next"))

    def test_the_tag_job_stays_in_a_group_no_push_shares(self):
        self.assertIn("github.event_name", TEXT.split("jobs:")[0])
        self.assertNotIn("concurrency", job("tag"))  # it keeps the workflow's per-event group

    def test_a_merge_cannot_displace_its_own_tag_run_in_the_queue(self):
        group = re.search(r"(?m)^concurrency:\n  group: (.*)$", TEXT).group(1)
        self.assertIn("github.event_name", group)  # one pending run per group, so one group each

    def test_the_force_push_uses_the_same_token_as_gh_so_checks_run_on_updates(self):
        block = job("pull-request")
        checkout = block[block.index("actions/checkout") : block.index("actions/setup-python")]
        self.assertIn("token: ${{ secrets.RELEASE_TOKEN || github.token }}", checkout)
        self.assertNotIn("persist-credentials: false", checkout)

    def test_the_tag_is_made_at_the_merge_commit_of_the_pull_request(self):
        block = job("tag")
        self.assertIn("ref: ${{ github.event.pull_request.merge_commit_sha }}", block)
        self.assertIn('--target "$MERGE_SHA"', block)

    def test_the_jobs_after_the_tag_hang_off_it(self):
        self.assertIn("needs: tag", job("test-tag"))
        self.assertIn("needs: [tag, test-tag]", job("mark-failed"))

    def test_only_a_tag_that_passed_its_tests_reaches_pypi(self):
        self.assertIn("needs: [tag, test-tag]", job("build"))
        self.assertIn("ref: v${{ needs.tag.outputs.version }}", job("build"))
        self.assertIn("needs: build", job("publish"))
        self.assertNotIn("\n    if:", job("build") + job("publish"))  # a failed need stops both

    def test_the_job_that_publishes_runs_none_of_our_code_and_holds_no_token(self):
        block = job("publish")
        self.assertNotIn("run:", block)
        self.assertNotIn("actions/checkout", block)
        self.assertNotIn("secrets.", block)
        self.assertIn("environment: pypi", block)
        self.assertNotIn("id-token", job("build"))


class PyPi(unittest.TestCase):
    """The PyPI page cannot follow a link inside the repository, so it has its own short text."""

    ROOT = Path(__file__).resolve().parent.parent

    def test_the_page_opens_like_the_readme_and_its_links_are_whole(self):
        page = (self.ROOT / "PYPI.md").read_text()
        self.assertIn('readme = "PYPI.md"', (self.ROOT / "pyproject.toml").read_text())
        readme = (self.ROOT / "README.md").read_text()
        self.assertIn(page.split("\n\n")[2], readme)
        self.assertIn(page.split("\n\n")[3], readme)
        for link in re.findall(r"\]\(([^)]+)\)", page):
            self.assertRegex(link, r"^https://")


if __name__ == "__main__":
    unittest.main()
