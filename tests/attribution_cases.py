"""Exact T06-03 inputs and values from the frozen design and contract."""

CASES = [
    (
        "T06-03-C01",
        {
            "source": "claude",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["birch", "path"]]},
            "expected_cards": {"birch": [["ID_r1_0", []]], "cedar": []},
        },
    ),
    (
        "T06-03-C02",
        {
            "source": "codex",
            "transcript": [
                ("CX_USER", "t1"),
                ("CX_PATCH", "item", {"{S}/work/birch/billing/export.py": "update"}, True),
                ("CX_AGENT", "Done.\ntabstop now: Billing export works"),
                ("CX_DONE",),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["birch", "path"]]},
            "expected_cards": {"birch": [["ID_r1_0", []]], "cedar": []},
        },
    ),
    (
        "T06-03-C03",
        {
            "source": "claude",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "r0", "Read", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "r0", "ok", False),
                ("ASSIST", "Done.\ntabstop now: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["birch", "path"]]},
            "expected_cards": {"birch": [["ID_r1_0", []]], "cedar": []},
        },
    ),
    (
        "T06-03-C04",
        {
            "source": "claude",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now: Billing export works"),
                ("U", "next"),
                ("U", "t2"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/tabstop/src/core.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now: Core parser fixed"),
                ("U", "next"),
            ],
            "expected_cards": {
                "birch": [["ID_r1_0", []]],
                "tabstop": [["ID_r2_0", []]],
                "cedar": [],
            },
        },
    ),
    (
        "T06-03-C05",
        {
            "source": "codex",
            "transcript": [
                ("CX_USER", "t1"),
                ("CX_PATCH", "item", {"{S}/work/birch/billing/export.py": "update"}, True),
                ("CX_AGENT", "Done.\ntabstop now: Billing export works"),
                ("CX_DONE",),
                ("CX_USER", "t2"),
                ("CX_PATCH", "item", {"{S}/work/tabstop/src/core.py": "update"}, True),
                ("CX_AGENT", "Done.\ntabstop now: Core parser fixed"),
                ("CX_DONE",),
            ],
            "expected_cards": {
                "birch": [["ID_r1_0", []]],
                "tabstop": [["ID_r2_0", []]],
                "cedar": [],
            },
        },
    ),
    (
        "T06-03-C06",
        {
            "source": "claude",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "r0", "Read", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "r0", "ok", False),
                ("TOOL", "e1", "Edit", {"file_path": "{S}/work/tabstop/src/core.py"}),
                ("RESULT", "e1", "ok", False),
                ("ASSIST", "Done.\ntabstop now: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {
                "state": "resolved",
                "cross": 1,
                "projects": [["birch", "path"], ["tabstop", "path"]],
            },
            "expected_cards": {
                "birch": [["ID_r1_0", ["cross-project"]]],
                "tabstop": [["ID_r1_0", ["cross-project"]]],
            },
            "expected_evidence": [
                ["read", "birch", "birch"],
                ["successful_change", "tabstop", "tabstop"],
            ],
        },
    ),
    (
        "T06-03-C07",
        {
            "source": "codex",
            "transcript": [
                ("CX_USER", "t1"),
                ("CX_CMD", "item", ["bash", "-lc", "ls"], "{S}/work/birch", 0),
                ("CX_PATCH", "item", {"{S}/work/tabstop/src/core.py": "update"}, True),
                ("CX_AGENT", "Done.\ntabstop now: Billing export works"),
                ("CX_DONE",),
            ],
            "expected_assoc": {
                "state": "resolved",
                "cross": 1,
                "projects": [["birch", "path"], ["tabstop", "path"]],
            },
            "expected_cards": {
                "birch": [["ID_r1_0", ["cross-project"]]],
                "tabstop": [["ID_r1_0", ["cross-project"]]],
            },
            "expected_evidence": [
                ["command_cwd", "birch", "birch"],
                ["successful_change", "tabstop", "tabstop"],
            ],
        },
    ),
    (
        "T06-03-C08",
        {
            "transcript": [
                ("U", "t1"),
                ("TOOL", "r0", "Read", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "r0", "ok", False),
                ("TOOL", "e1", "Edit", {"file_path": "{S}/work/tabstop/src/core.py"}),
                ("RESULT", "e1", "ok", False),
                ("ASSIST", "Done.\ntabstop now [birch]: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["birch", "tag"]]},
            "expected_cards": {"birch": [["ID_r1_0", []]], "tabstop": []},
        },
    ),
    (
        "T06-03-C09",
        {
            "transcript": [
                ("U", "t1"),
                ("TOOL", "r0", "Read", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "r0", "ok", False),
                ("TOOL", "e1", "Edit", {"file_path": "{S}/work/tabstop/src/core.py"}),
                ("RESULT", "e1", "ok", False),
                ("ASSIST", "Done.\ntabstop now [birch,tabstop]: Shared checks pass"),
                ("U", "next"),
            ],
            "expected_assoc": {
                "state": "resolved",
                "cross": 1,
                "projects": [["birch", "tag"], ["tabstop", "tag"]],
            },
            "expected_cards": {
                "birch": [["ID_r1_0", ["cross-project"]]],
                "tabstop": [["ID_r1_0", ["cross-project"]]],
            },
        },
    ),
    (
        "T06-03-C10",
        {
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now [cedar]: Cedar checks pass"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["cedar", "tag"]]},
            "expected_cards": {"cedar": [["ID_r1_0", []]], "birch": []},
        },
    ),
    (
        "T06-03-C11",
        {
            "transcript": [
                ("U", "t1"),
                ("TOOL", "r0", "Read", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "r0", "ok", False),
                ("TOOL", "e1", "Edit", {"file_path": "{S}/work/tabstop/src/core.py"}),
                ("RESULT", "e1", "ok", False),
                ("ASSIST", "Done.\ntabstop now [Birch,BIRCH]: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["birch", "tag"]]},
            "expected_cards": {"birch": [["ID_r1_0", []]], "tabstop": []},
        },
    ),
    (
        "T06-03-C12",
        {
            "transcript": [
                ("U", "t1"),
                ("TOOL", "r0", "Read", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "r0", "ok", False),
                ("TOOL", "e1", "Edit", {"file_path": "{S}/work/tabstop/src/core.py"}),
                ("RESULT", "e1", "ok", False),
                ("ASSIST", "Done.\ntabstop now [PROJECT_ID_BIRCH]: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["birch", "tag"]]},
            "expected_cards": {"birch": [["ID_r1_0", []]], "tabstop": []},
        },
    ),
    (
        "T06-03-C13",
        {
            "transcript": [
                ("U", "t1"),
                ("TOOL", "r0", "Read", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "r0", "ok", False),
                ("TOOL", "e1", "Edit", {"file_path": "{S}/work/tabstop/src/core.py"}),
                ("RESULT", "e1", "ok", False),
                ("ASSIST", "Done.\ntabstop[birch] now: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["birch", "tag"]]},
            "expected_cards": {"birch": [["ID_r1_0", []]], "tabstop": []},
        },
    ),
    (
        "T06-03-C14",
        {
            "setup": "default",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now [nosuch]: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "unresolved", "cross": 0, "projects": []},
            "expected_problems": [["tag-unknown", "nosuch"]],
        },
    ),
    (
        "T06-03-C15",
        {
            "setup": "dup",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now [app]: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "unresolved", "cross": 0, "projects": []},
            "expected_problems": [["tag-ambiguous", "app"]],
        },
    ),
    (
        "T06-03-C16",
        {
            "setup": "default",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now [birch,]: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "unresolved", "cross": 0, "projects": []},
            "expected_problems": [["tag-malformed", "tabstop now [birch,]: Billing export works"]],
        },
    ),
    (
        "T06-03-C17",
        {
            "setup": "default",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now [birch,nosuch]: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "unresolved", "cross": 0, "projects": []},
            "expected_problems": [["tag-unknown", "nosuch"]],
        },
    ),
    (
        "T06-03-C18",
        {
            "setup": "default",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/cedar/main.go"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now: Birch is ready"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "resolved", "cross": 0, "projects": [["cedar", "path"]]},
            "expected_problems": [],
        },
    ),
    (
        "T06-03-C19",
        {
            "setup": "default",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "e0", "Edit", {"file_path": "{S}/work/birch/billing/export.py"}),
                ("RESULT", "e0", "ok", False),
                ("ASSIST", "Done.\ntabstop now [harn]: Billing export works"),
                ("U", "next"),
            ],
            "expected_assoc": {"state": "unresolved", "cross": 0, "projects": []},
            "expected_problems": [["tag-unknown", "harn"]],
        },
    ),
    (
        "T06-03-C20",
        {
            "line": "tabstop now [birch]: Billing export works",
            "expected": {"kind": "state", "aliases": ["birch"], "problem": None},
        },
    ),
    (
        "T06-03-C21",
        {
            "line": "tabstop decided [birch,tabstop]: Shared checks pass",
            "expected": {"kind": "decided", "aliases": ["birch", "tabstop"], "problem": None},
        },
    ),
    (
        "T06-03-C22",
        {
            "line": "tabstop now []: Billing export works",
            "expected": {"kind": None, "aliases": [], "problem": "tag-malformed"},
        },
    ),
    (
        "T06-03-C23",
        {
            "line": "tabstop now [birch,]: Billing export works",
            "expected": {"kind": None, "aliases": [], "problem": "tag-malformed"},
        },
    ),
    (
        "T06-03-C24",
        {
            "line": "tabstop now [birch, tabstop]: Billing export works",
            "expected": {"kind": None, "aliases": [], "problem": "tag-malformed"},
        },
    ),
    (
        "T06-03-C25",
        {
            "line": "tabstop now [har nx]: Billing export works",
            "expected": {"kind": None, "aliases": [], "problem": "tag-malformed"},
        },
    ),
    (
        "T06-03-C26",
        {
            "line": "tabstop now [birch: Billing export works",
            "expected": {"kind": None, "aliases": [], "problem": "tag-malformed"},
        },
    ),
    (
        "T06-03-C27",
        {
            "line": "tabstop now[birch]: Billing export works",
            "expected": {"kind": None, "aliases": [], "problem": "tag-malformed"},
        },
    ),
    (
        "T06-03-C28",
        {
            "line": "tabstop now: Birch is ready",
            "expected": {"kind": "state", "aliases": [], "problem": None},
        },
    ),
    (
        "T06-03-C29",
        {
            "line": "tabstop now [[birch]]: Billing export works",
            "expected": {"kind": None, "aliases": [], "problem": "tag-malformed"},
        },
    ),
    (
        "T06-03-C30",
        {
            "line": (
                "Billing is done.\ntabstop now: First fact\ntabstop decided [birch,: Second fact"
            ),
            "expected": {
                "notes": 1,
                "problems": [["tag-malformed", "tabstop decided [birch,: Second fact"]],
                "final_block_starts_at": 1,
            },
        },
    ),
    (
        "T06-03-C32",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ("U", "t1"),
                ("ASSIST", "Done.\ntabstop now: Planning is done"),
                ("U", "next"),
            ],
            "expected_assoc": {
                "state": "resolved",
                "cross": 0,
                "projects": [["cedar", "start_folder"]],
            },
            "expected_cards": {"cedar": [["ID_r1_0", ["fallback"]]]},
            "expected_problems": [],
        },
    ),
    (
        "T06-03-C33",
        {
            "source": "codex",
            "start_alias": "cedar",
            "transcript": [
                ("CX_USER", "t1"),
                ("CX_AGENT", "Done.\ntabstop now: Planning is done"),
                ("CX_DONE",),
            ],
            "expected_assoc": {
                "state": "resolved",
                "cross": 0,
                "projects": [["cedar", "start_folder"]],
            },
            "expected_cards": {"cedar": [["ID_r1_0", ["fallback"]]]},
            "expected_problems": [],
        },
    ),
    (
        "T06-03-C34",
        {
            "source": "claude",
            "start_alias": "cedar",
            "transcript": [
                ("U", "t1"),
                ("TOOL", "r0", "Read", {"file_path": "{S}/elsewhere/unregistered.txt"}),
                ("RESULT", "r0", "ok", False),
                ("ASSIST", "Done.\ntabstop now: Planning is done"),
                ("U", "next"),
            ],
            "expected_assoc": {
                "state": "resolved",
                "cross": 0,
                "projects": [["cedar", "start_folder"]],
            },
            "expected_cards": {"cedar": [["ID_r1_0", ["fallback"]]]},
            "expected_problems": [],
        },
    ),
    (
        "T06-03-C35",
        {
            "source": "claude",
            "start_alias": "unregistered",
            "transcript": [
                ("U", "t1"),
                ("ASSIST", "Done.\ntabstop now: Planning is done"),
                ("U", "next"),
            ],
            "expected_assoc": {
                "state": "resolved",
                "cross": 0,
                "projects": [["unregistered", "start_folder"]],
            },
            "expected_cards": {},
            "expected_problems": [],
        },
    ),
]
