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

FLOWS = Path(__file__).resolve().parent.parent / ".github/workflows"
TEXT = (FLOWS / "release.yml").read_text()
PUBLISH = (FLOWS / "publish.yml").read_text()


def job(name: str, text: str = TEXT) -> str:
    found = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [\w-]+:\n|\Z)", text)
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

    def test_the_tests_run_on_the_released_commit_and_not_on_a_tag_that_could_move(self):
        self.assertIn("sha: ${{ steps.make.outputs.sha }}", job("tag"))
        self.assertIn("ref: ${{ needs.tag.outputs.sha }}", job("test-tag"))

    def test_a_release_is_a_pre_release_until_its_tests_pass(self):
        self.assertIn("gh release create", job("tag"))
        self.assertIn("--prerelease --target", job("tag"))
        block = job("ready")
        self.assertIn("needs: [tag, test-tag]", block)
        self.assertNotIn("\n    if:", block)  # so a failed test run stops it
        self.assertIn("--prerelease=false", block)
        self.assertIn("gh workflow run publish.yml", block)
        # the mark and the notice come before anything that can fail half way
        steps = ["statuses/${SHA}", "NOT ON PYPI YET.", "--prerelease=false", "gh workflow run"]
        self.assertEqual(sorted(steps, key=block.index), steps)
        self.assertIn('-f context="release tests"', block)

    def test_this_workflow_never_holds_the_pypi_identity(self):
        self.assertNotIn("id-token", TEXT)
        self.assertNotIn("pypi-publish", TEXT)


class Publishing(unittest.TestCase):
    def test_it_is_started_by_hand_or_by_the_release_and_only_on_main(self):
        on = PUBLISH.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(re.findall(r"(?m)^  (\w+):", on), ["workflow_dispatch"])
        for name in ("build", "report"):
            self.assertIn("github.ref == 'refs/heads/main'", job(name, PUBLISH))

    def test_it_refuses_a_commit_that_is_not_the_tested_release(self):
        block = job("build", PUBLISH)
        for check in (
            '[ "$(git rev-parse HEAD)" = "$SHA" ]',
            'git merge-base --is-ancestor "$SHA" origin/main',
            '[ "$(git rev-parse "refs/tags/v${VERSION}^{commit}")" = "$SHA" ]',
            "commits/${SHA}/statuses",
            '.context == "release tests" and .creator.login == "github-actions[bot]"',
            '[ "$tested" = success ]',
        ):
            self.assertIn(check, block)
        self.assertLess(block.index('"$tested" ='), block.index("python -m build"))
        for run in re.findall(r"(?s)run: \|(.*?)(?=\n      - |\Z)", block):
            self.assertNotIn("${{", run)  # what a person types reaches the shell through env only

    def test_the_job_that_publishes_runs_none_of_our_code_and_holds_no_token(self):
        block = job("publish", PUBLISH)
        self.assertIn("needs: build", block)
        self.assertNotIn("\n    if:", block)
        for word in ("run:", "actions/checkout", "secrets."):
            self.assertNotIn(word, block)
        self.assertIn("environment: pypi", block)
        self.assertEqual(PUBLISH.count("id-token"), 1)

    def test_a_failed_upload_is_said_on_the_release_and_a_later_one_takes_it_back(self):
        block = job("report", PUBLISH)
        self.assertIn("needs: [build, publish]", block)
        self.assertIn("always()", block)
        self.assertIn("needs.publish.result == 'success'", block)
        self.assertIn("NOT ON PYPI YET.", block)
        self.assertIn("skip-existing: true", job("publish", PUBLISH))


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
