# Tabstop 0.3.0 audit

The checks made on Tabstop 0.3.0 before its release, what they found and how each finding was fixed.

Fixes are named by their commit subject in the private development repository. The public repository starts with a single commit, so the commits that made the fixes are not in its history.

## Date and scope

Audited between 22 and 28 November 2026. The first round covered the full product on 22 November. The second round on 25 November re-checked everything after the fixes. A third review on 27 and 28 November covered the status-only 0.3.0 tree that is published. Commands that are not shipped (todo, done, reopen, review, watch, report, standup, ask and init) were audited earlier and are not part of this report.

## Who checked

- Eight Claude agents, each on one area. Front docs, architecture docs, the command reference, GitHub settings, security, images, a stranger's install, and every command run on a copy of real data.
- Codex, which read every doc on its own and then reviewed the code over many rounds. The last rounds raised only findings that do not block normal use, and those are listed for 0.3.1 instead of being fixed in this release.
- Five Codex audits at high reasoning on 27 November, each given one focus, such as secrets, home paths and privacy, install and uninstall and settings, or data and JSON contracts.
- Four focused reviews and three secrets re-reviews on 28 November, described below.
- The maintainer, who ran every command by hand on a copy of real data on 28 November.
- gitleaks over the full history and, for the public tree, over the files alone.
- pip-audit and bandit. pip-audit found nothing, because Tabstop has no runtime dependencies. bandit gave 131 results, which were triaged one by one, and none was a real problem.

This is our own audit. Nobody outside the project has reviewed it, and it is not a security certification. Anyone can repeat the checks, and reports of anything we missed are welcome through SECURITY.md.

## Findings of 22 November and how each was fixed

| Finding | Fixed by |
|---|---|
| A1 The docs said Tabstop reads nothing before install, but it lists history folders and file names | docs: say what leaves your computer and what we defend against |
| A2 "Nothing leaves this computer." was too absolute | the first-run line was reworded, fix(cli): first-run line no longer promises nothing leaves the computer |
| A3 Typed secrets are stored as typed and the docs did not say so | docs: say what leaves your computer and what we defend against |
| A4 The remove-everything steps missed some places | docs: keep removal steps safe and state folder modes exactly and docs: welcome contributors, state limits and removal steps exactly |
| A5 Python 3.11 was claimed but not tested in CI | ci: test Python 3.11 and add classifiers so the 3.10-3.13 claim holds |
| A6 Wrong facts in the architecture and reference docs | docs: fix architecture and reference facts the code contradicts and docs: say "your projects" and "each new Claude Code session" |
| B7 to B9 Contributor welcome in README, CONTRIBUTING and the bug form | docs: welcome contributors, state limits and removal steps exactly |
| C10 to C12 Demo GIF faults | the re-recorded demo, docs(demo): re-record the demo with consistent state and clearer text |
| D13 install wrote a temporary file under a fixed name without refusing symlinks | fix(settings): write through a unique temp file that never follows symlinks |

## Findings of 25 November and how each was fixed

| Finding | Fixed by |
|---|---|
| 1 First-run line "Nothing leaves this computer." printed before commands that call a model | the command set was cut to status only, which removed those commands, and the line was reworded. feat(status): cut Tabstop to status only before its first release and fix(cli): first-run line no longer promises nothing leaves the computer |
| 2 Old results read as today, because bare clock times had no day | fix(output): a time from another day says its day |
| 3 `agents` list and detail disagreed about edits | fix(agents): count edits outside the project apart in list and detail |
| 4 Uninstalling a folder that was never on said it was turned off | fix(install): uninstall of a folder that was never on says so |
| 5 Wrong turn-off hint after installing from another folder | fix(install): turn-off hint names the folder installed from elsewhere |
| 6 A private name in the release tree | docs: no private product names in the shipped text and tests |
| 7 to 18 Wrong or overstated sentences in README, SECURITY, privacy, architecture and reference | docs(privacy): state what is read and where text is kept, docs(architecture): list what the reader and store really keep, docs: match command docs and samples to what the program does, docs(architecture): match the hooks, store and CI to the code, docs: close the small gaps the re-audit found in the front docs and docs(design): say exactly what check, writes and hooks do |
| 19 CI had never run because of an organisation billing block | cleared on GitHub before the first public run |
| 20 and 21 Fixed main not on GitHub, and private vulnerability reporting off | both are part of the release steps |

The hand-test round after that fixed more output faults. Examples are "fix(agents): count a subagent's turns, not its idle gaps" and "fix(agents): a docs-only run needs no test run". The status-only cut is "feat(status): cut Tabstop to status only before its first release" and the commits around it.

## Review of 27 and 28 November

This review covered the status-only tree that is published. Its reports are private, so this section states what was done and what it led to.

1. On 27 November five Codex audits ran at high reasoning, each given one focus, such as secrets, home paths and privacy, install and uninstall and settings, or data and JSON contracts. They found blockers.
2. Fix lanes ran in parallel. Each fix was then reviewed by Codex on its own, and later rounds reviewed the diff of every fix.
3. On 28 November a batch fixed 21 items that had been left for later. Four focused reviews then ran on that batch, followed by three secrets re-reviews. Every leak they found was fixed and tested.
4. The maintainer then tested every command by hand on a copy of real data. That found 12 issues, mostly output that read wrongly or was laid out badly. All 12 were fixed, each with a test that fails without the fix, and the fixes were reviewed. Those reviews then raised more findings in the same areas, and the ones that block normal use were fixed as well.

The full test suite passes on the final commit, with 2612 tests.

## Left for 0.3.1

Some findings do not block normal use, so they are not fixed in 0.3.0 and are listed for 0.3.1. Examples are the ordering of notes written within the same second, prose that looks like a password staying masked, and edge cases in Windows names.

## What was not covered

- Windows and macOS runtime behaviour beyond what CI runs.
- Links, badges and GitHub's own rendering while the repo was private.
- Any model output, because Tabstop calls no model in this version.
- The behaviour of Claude Code and Codex CLI themselves.
- Long-term use on stores much larger than the ones tested.
