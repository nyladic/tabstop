"""Frozen T06-01 capture cases. Attribution assertions belong to T06-03."""

CASES = [
    (
        "T06-01-C01",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Read", {"file_path": "{birch}/billing/export.py"}],
                ["RESULT", "a", "ok", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["read", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C02",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                [
                    "TOOL",
                    "a",
                    "Edit",
                    {
                        "file_path": "{birch}/billing/export.py",
                        "old_string": "a",
                        "new_string": "b",
                    },
                ],
                ["RESULT", "a", "edited", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C03",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Write", {"file_path": "{birch}/billing/new.py", "content": "x"}],
                ["RESULT", "a", "created", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C04",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                [
                    "TOOL",
                    "a",
                    "NotebookEdit",
                    {"notebook_path": "{birch}/billing/n.ipynb", "new_source": "x"},
                ],
                ["RESULT", "a", "ok", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C05",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Read", {"path": "{birch}/billing/export.py"}],
                ["RESULT", "a", "ok", False],
                ["TOOL", "b", "Edit", {"file_path": 7}],
                ["RESULT", "b", "ok", False],
                ["TOOL", "c", "Glob", {"pattern": "{birch}/**"}],
                ["RESULT", "c", "ok", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C06",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Read", {"file_path": "{birch}/billing/export.py"}],
                ["RESULT", "a", "ok", False],
                ["TOOL", "b", "Edit", {"file_path": "{birch}/billing/export.py"}],
                ["RESULT", "b", "edited", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["read", "birch", "birch"], ["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C07",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Edit", {"file_path": "{birch}/billing/export.py"}],
                ["RESULT", "a", "edited", False],
                ["TOOL", "b", "Edit", {"file_path": "{birch}/billing/export.py"}],
                ["RESULT", "b", "nope", True],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [
                ["attempted_change", "birch", "birch"],
                ["successful_change", "birch", "birch"],
            ],
        },
    ),
    (
        "T06-01-C08",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Edit", {"file_path": "{birch}/billing/export.py"}],
                ["RESULT", "a", "old_string not found", True],
                ["ASSIST", "Could not edit.\ntabstop now: Billing export edit failed"],
                ["U", "next"],
            ],
            "expected_evidence": [["attempted_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C09",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Write", {"file_path": "{birch}/billing/new.py"}],
                ["ASSIST", "Stopped.\ntabstop now: Billing file not written"],
                ["U", "next"],
            ],
            "expected_evidence": [["attempted_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C10",
        {
            "source": "codex",
            "start_alias": "cedar",
            "transcript": [
                ["CX_USER", "fix billing"],
                ["CX_PATCH", "item", {"{birch}/billing/export.py": "update"}, False],
                ["CX_AGENT", "Patch failed.\ntabstop now: Billing patch failed"],
                ["CX_DONE"],
            ],
            "expected_evidence": [["attempted_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C11",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "git -C {birch} status --short"}],
                ["RESULT", "a", "", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["command_cwd", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C12",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cat {birch}/billing/export.py"}],
                ["RESULT", "a", "x", False],
                ["TOOL", "b", "Bash", {"command": "ls {birch}/billing"}],
                ["RESULT", "b", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["command_cwd", "birch", "birch"], ["command_path", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C13",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cd {birch} && cat billing/export.py"}],
                ["RESULT", "a", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["command_cwd", "birch", "birch"], ["command_path", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C14",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": 'codex exec -C {birch} "fix billing"'}],
                ["RESULT", "a", "", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["command_cwd", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C15",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cp {birch}/README.md {tabstop}/src/README.md"}],
                ["RESULT", "a", "", False],
                ["TOOL", "b", "Bash", {"command": "git status"}],
                ["RESULT", "b", "", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [
                ["command_path", "birch", "birch"],
                ["command_path", "tabstop", "tabstop"],
            ],
        },
    ),
    (
        "T06-01-C16",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Edit", {"file_path": "{birch}/billing/export.py"}],
                ["RESULT", "a", "edited", False],
                ["ASSIST", "Done."],
                ["U", "second"],
                ["TOOL", "b", "Read", {"file_path": "{tabstop}/src/core.py"}],
                ["RESULT", "b", "x", False],
                ["ASSIST", "Ok."],
                ["U", "third"],
            ],
            "expected": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C17",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cd {birch}"}],
                ["RESULT", "a", "", False],
                ["TOOL", "b", "Bash", {"command": "cat billing/export.py"}],
                ["RESULT", "b", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["command_cwd", "birch", "birch"], ["command_path", "cedar", "cedar"]],
            "entry_cwd": "{cedar}",
        },
    ),
    (
        "T06-01-C18",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cd {birch}; cat billing/export.py"}],
                ["RESULT", "a", "x", False],
                ["TOOL", "b", "Bash", {"command": "cd {birch} || cat billing/export.py"}],
                ["RESULT", "b", "x", False],
                ["TOOL", "c", "Bash", {"command": "(cd {birch} && cat billing/export.py)"}],
                ["RESULT", "c", "x", False],
                ["TOOL", "d", "Bash", {"command": "cd {birch} && cat billing/export.py | head"}],
                ["RESULT", "d", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C19",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cd {birch} && cat billing/export.py"}],
                ["RESULT", "a", "cat: no such file", True],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C20",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cat $BIRCH/billing/export.py"}],
                ["RESULT", "a", "x", False],
                ["TOOL", "b", "Bash", {"command": "cat ${BIRCH}/billing/export.py"}],
                ["RESULT", "b", "x", False],
                ["TOOL", "c", "Bash", {"command": "cat $(pwd)/billing/export.py"}],
                ["RESULT", "c", "x", False],
                ["TOOL", "d", "Bash", {"command": "cat `pwd`/x"}],
                ["RESULT", "d", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C21",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cat ~/work/birch/README.md"}],
                ["RESULT", "a", "x", False],
                ["TOOL", "b", "Bash", {"command": "cat {birch}/billing/*.py"}],
                ["RESULT", "b", "x", False],
                ["TOOL", "c", "Bash", {"command": "cat {birch}/billing/{export,util}.py"}],
                ["RESULT", "c", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C22",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cat {birch}/README.md > {S}/out.txt"}],
                ["RESULT", "a", "", False],
                ["TOOL", "b", "Bash", {"command": "cat <<EOF\n{birch}/README.md\nEOF"}],
                ["RESULT", "b", "", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C23",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": 'cat "{birch}/README.md'}],
                ["RESULT", "a", "x", False],
                ["TOOL", "b", "Bash", {"command": 'git -C "{birch}\'s" status'}],
                ["RESULT", "b", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C24",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "rg --hidden pattern {birch}/billing"}],
                ["RESULT", "a", "x", False],
                ["TOOL", "b", "Bash", {"command": "sed -n 1,5p {birch}/README.md"}],
                ["RESULT", "b", "x", False],
                ["TOOL", "c", "Bash", {"command": "head -n 3 -- {birch}/README.md"}],
                ["RESULT", "c", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [
                ["command_cwd", "birch", "birch"],
                ["command_path", "birch", "birch"],
                ["command_path", "birch", "birch"],
            ],
        },
    ),
    (
        "T06-01-C25",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "mv {birch}/billing/a.py {birch}/billing/b.py"}],
                ["RESULT", "a", "", False],
                ["TOOL", "b", "Bash", {"command": "rm {tabstop}/src/old.py"}],
                ["RESULT", "b", "", False],
                ["TOOL", "c", "Bash", {"command": "npm test"}],
                ["RESULT", "c", "", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [
                ["command_path", "birch", "birch"],
                ["command_path", "birch", "birch"],
                ["command_path", "tabstop", "tabstop"],
            ],
        },
    ),
    (
        "T06-01-C26",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cat billing/export.py"}],
                ["RESULT", "a", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
            "entry_cwd": None,
        },
    ),
    (
        "T06-01-C27",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "cat billing/export.py"}],
                ["RESULT", "a", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["command_path", "birch", "birch"]],
            "entry_cwd": "{birch}",
        },
    ),
    (
        "T06-01-C28",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Bash", {"command": "sed -i -e s/a/b/ -e s/c/d/ {birch}/README.md"}],
                ["RESULT", "a", "", False],
                ["TOOL", "b", "Bash", {"command": "git --git-dir={birch}/.git status"}],
                ["RESULT", "b", "", False],
                ["TOOL", "c", "Bash", {"command": "echo {birch}/README.md"}],
                ["RESULT", "c", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C29",
        {
            "source": "codex",
            "start_alias": "cedar",
            "transcript": [
                ["CX_USER", "check billing"],
                ["CX_CMD", "protocol", ["bash", "-lc", "ls"], "{birch}", 0],
                ["CX_AGENT", "Done."],
                ["CX_DONE"],
            ],
            "expected": [["command_cwd", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C30",
        {
            "source": "codex",
            "start_alias": "cedar",
            "transcript": [
                ["CX_USER", "check billing"],
                ["CX_CMD", "item", ["bash", "-lc", "ls"], "{birch}", 0],
                ["CX_AGENT", "Done."],
                ["CX_DONE"],
            ],
            "expected": [["command_cwd", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C31",
        {
            "source": "codex",
            "start_alias": "cedar",
            "transcript": [
                ["CX_USER", "fix billing"],
                [
                    "CX_PATCH",
                    "protocol",
                    {"{birch}/billing/export.py": "update", "{tabstop}/src/core.py": "add"},
                    True,
                ],
                ["CX_AGENT", "Done."],
                ["CX_DONE"],
            ],
            "expected": [
                ["successful_change", "birch", "birch"],
                ["successful_change", "tabstop", "tabstop"],
            ],
        },
    ),
    (
        "T06-01-C32",
        {
            "source": "codex",
            "start_alias": "cedar",
            "transcript": [
                ["CX_USER", "fix billing"],
                ["CX_PATCH", "item", {"{birch}/billing/export.py": "update"}, True],
                ["CX_AGENT", "Done."],
                ["CX_DONE"],
            ],
            "expected": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C33",
        {
            "source": "codex",
            "start_alias": "cedar",
            "transcript": [
                ["CX_USER", "check billing"],
                ["CX_CMD", "item", ["bash", "-lc", "cat $P/x"], "{birch}", 1],
                ["CX_CMD", "item", ["bash", "-lc", "ls"], "", 0],
                ["CX_AGENT", "Done."],
                ["CX_DONE"],
            ],
            "expected": [],
        },
    ),
    (
        "T06-01-C34",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Read", {"file_path": "{S}/elsewhere/unregistered.txt"}],
                ["RESULT", "a", "x", False],
                ["TOOL", "b", "Read", {"file_path": "{birch}/README.md"}],
                ["RESULT", "b", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected": [["read", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C35",
        {
            "batches": [
                [
                    ["U", "t1"],
                    ["TOOL", "a", "Edit", {"file_path": "{birch}/billing/export.py"}],
                    ["RESULT", "a", "ok", False],
                    ["ASSIST", "Done.\ntabstop now: Billing export works"],
                    ["U", "next"],
                ]
            ],
            "reads": 3,
            "expected_rows": {
                "turn_evidence": 1,
                "note_rows": 1,
                "note_attribution": 1,
                "note_projects": 1,
                "note_turns": 1,
            },
        },
    ),
    (
        "T06-01-C36",
        {
            "batches": [
                [
                    ["U", "t1"],
                    ["TOOL", "a", "Read", {"file_path": "{birch}/README.md"}],
                    ["RESULT", "a", "x", False],
                    ["TOOL", "b", "Read", {"file_path": "{birch}/README.md"}],
                    ["RESULT", "b", "x", False],
                    ["ASSIST", "Done."],
                    ["U", "next"],
                ]
            ],
            "reads": 2,
            "expected_rows": {"turn_evidence": 2},
        },
    ),
    (
        "T06-01-C37",
        {
            "batches": [
                [["U", "t1"], ["ASSIST", "Working.\ntabstop now: Billing export works"]],
                [["TOOL", "a", "Edit", {"file_path": "{birch}/billing/export.py"}]],
                [["RESULT", "a", "ok", False]],
                [["U", "next"]],
            ],
            "expected_after_each_read": [
                {"turn_evidence": 0, "note_rows": 1, "attribution_turns": 1},
                {"turn_evidence": 1, "note_rows": 1, "attribution_turns": 1},
                {"turn_evidence": 1, "note_rows": 1, "attribution_turns": 1},
                {"turn_evidence": 1, "note_rows": 1, "attribution_turns": 2},
            ],
            "expected_final": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C38",
        {
            "batches": [
                [["U", "t1"], ["TOOL", "a", "Edit", {"file_path": "{birch}/billing/export.py"}]],
                [["RESULT", "a", "edited", False], ["ASSIST", "Done."], ["U", "next"]],
            ],
            "expected_after_each_read": [{"turn_evidence": 1}, {"turn_evidence": 1}],
            "expected_final": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C39",
        {
            "batches": [
                [
                    ["U", "t1"],
                    ["TOOL", "a", "Edit", {"file_path": "{birch}/billing/export.py"}],
                    ["RESULT", "a", "edited", False],
                    ["ASSIST", "Done."],
                    ["U", "next"],
                ],
                [
                    ["TOOL", "b", "Read", {"file_path": "{tabstop}/src/core.py"}],
                    ["RESULT", "b", "x", False],
                ],
            ],
            "expected_after_each_read": [{"turn_evidence": 1}, {"turn_evidence": 2}],
            "expected_final": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C40",
        {
            "batches": [
                [
                    ["CX_USER", "fix billing"],
                    ["CX_AGENT", "Done.\ntabstop now: Billing export works"],
                ],
                [["CX_PATCH", "item", {"{birch}/billing/export.py": "update"}, True]],
                [["CX_DONE"]],
            ],
            "expected_after_each_read": [
                {"turn_evidence": 0},
                {"turn_evidence": 1},
                {"turn_evidence": 1},
            ],
            "expected_final": [["successful_change", "birch", "birch"]],
        },
    ),
    (
        "T06-01-C41",
        {
            "transcript": [
                ["U", "t1"],
                [
                    "TOOL",
                    "a",
                    "Bash",
                    {"command": "cd {birch} && cat billing/export.py; touch {S}/pwned"},
                ],
                ["RESULT", "a", "", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected_spawned": 0,
            "expected": [],
        },
    ),
    (
        "T06-01-C42",
        {
            "transcript": [
                ["U", "t1"],
                ["TOOL", "a", "Read", {"file_path": "{birch}/billing/export.py"}],
                ["RESULT", "a", "x", False],
                ["ASSIST", "Done."],
                ["U", "next"],
            ],
            "expected_spawned": 0,
            "expected": [["read", "birch", "birch"]],
        },
    ),
]
