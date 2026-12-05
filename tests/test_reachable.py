"""Nothing is built and forgotten: every top-level function and class is reached from a product
entry point, and every table
is both written and read by the product. Tests do not count as callers."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import re
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "tabstop"
# Entry points, as (module, name). Module-level code of every module is also a root: it builds the
# dispatch tables and constants.
ENTRY_POINTS = {
    ("app", "main"),
    ("app", "run"),
    ("claude", "hook"),
    ("claude", "prompt"),
    ("claude", "stop"),
    ("reader", "run"),
}
# Defined and deliberately not reached. None: whatever tests alone call (the reference forms the
# live paths are compared with) lives in tests/, so the rule is strict.
ALLOWED: dict[str, str] = {
    "changed_text": "an old layout helper, still used by tests",
    "commit_rows": "an old layout helper, still used by tests",
    "facts_of": "an old layout helper, still used by tests",
    "edit_words": "an old layout helper, still used by tests",
    "tests_fact": "an old layout helper, still used by tests",
    "outside_line": "an old layout helper, still used by tests",
}

# Entry points that the command layer will call on the export and import branch. They count as
# roots until then, so the code under them is still checked. A name that a real entry point now
# reaches must be removed from here.
PENDING_ROOTS: dict[str, str] = {
    "encrypt": "tabstop export writes the bundle through it",
    "decrypt": "tabstop import reads the bundle through it",
    "generate_passphrase": "tabstop export --generate-passphrase uses it",
}

# Tables that may lack a product read or write.
TABLES_ALLOWED: dict[str, str] = {
    "reports": "older versions saved reports here, so erase still deletes what is left in it",
}


def modules() -> dict[str, ast.Module]:
    return {
        str(path.relative_to(PACKAGE).with_suffix("")): ast.parse(path.read_text())
        for path in sorted(PACKAGE.rglob("*.py"))
    }


def references(node: ast.AST) -> set[str]:
    """Every name a piece of code can reach: names, attributes, and strings that equal a name
    (dispatch by command word)."""
    found = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            found.add(child.id)
        elif isinstance(child, ast.Attribute):
            found.add(child.attr)
        elif isinstance(child, ast.alias):
            found.add(child.name.split(".")[-1])
        elif (
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and len(child.value) < 60
        ):
            found.add(child.value)
    return found


def is_reexport(statement: ast.stmt) -> bool:
    """A shim's `from .x import a` and `__all__`: they keep old import paths working, not a
    caller."""
    if isinstance(statement, ast.ImportFrom):
        return bool(statement.level)
    return isinstance(statement, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == "__all__" for t in statement.targets
    )


def unreachable(pending_roots=True) -> dict[str, str]:
    defs, roots = {}, set()
    for module, tree in modules().items():
        for statement in tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defs.setdefault(statement.name, []).append((module, statement))
            elif not is_reexport(statement):
                roots |= references(statement)
    roots |= {name for module, name in ENTRY_POINTS}
    if pending_roots:
        roots |= set(PENDING_ROOTS)
    reached, queue = set(), list(roots)
    while queue:
        name = queue.pop()
        if name in reached:
            continue
        reached.add(name)
        for _, node in defs.get(name, []):
            queue.extend(references(node) - reached)
    return {
        name: modules_
        for name, found in defs.items()
        if name not in reached
        for modules_ in [found[0][0]]
    }


class Reachable(unittest.TestCase):
    def test_every_top_level_function_and_class_is_reached_from_an_entry_point(self):
        dead = {name: module for name, module in unreachable().items() if name not in ALLOWED}
        self.assertEqual(
            dead,
            {},
            "no path from cli, the hooks or the reader; delete it, or call it, or allowlist it "
            "with a reason",
        )

    def test_the_allowlist_has_no_stale_entries(self):
        self.assertEqual(
            sorted(set(ALLOWED) - set(unreachable())),
            [],
            "now reached or gone: remove it from ALLOWED",
        )
        self.assertTrue(all(reason.strip() for reason in ALLOWED.values()))

    def test_pending_roots_are_still_not_reached_by_the_product(self):
        self.assertEqual(
            sorted(set(PENDING_ROOTS) - set(unreachable(pending_roots=False))),
            [],
            "now reached by a real entry point: remove it from PENDING_ROOTS",
        )
        self.assertTrue(all(reason.strip() for reason in PENDING_ROOTS.values()))


def sql_strings() -> list[str]:
    return [
        node.value
        for tree in modules().values()
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) > 8
    ]


class Tables(unittest.TestCase):
    def test_every_table_has_a_product_write_and_a_product_read(self):
        text = "\n".join(sql_strings())
        tables = set(re.findall(r"CREATE (?:VIRTUAL )?TABLE (?:IF NOT EXISTS )?(\w+)", text))
        self.assertGreater(len(tables), 10)
        derived = set(
            re.findall(
                r'"(\w+)"',
                "".join(
                    re.findall(
                        r"DERIVED_TABLES = \(([^)]*)\)",
                        "\n".join(p.read_text() for p in PACKAGE.rglob("*.py")),
                    )
                ),
            )
        )
        writes = (
            set(
                re.findall(
                    r"(?:INSERT (?:OR \w+ )?INTO|UPDATE|DELETE FROM|ALTER TABLE)\s+(\w+)", text
                )
            )
            | derived
        )
        reads = set(re.findall(r"(?<!DELETE )(?:FROM|JOIN)\s+(\w+)", text))
        missing = {
            table: [
                kind for kind, seen in (("write", writes), ("read", reads)) if table not in seen
            ]
            for table in tables
            if table not in TABLES_ALLOWED and (table not in writes or table not in reads)
        }
        self.assertEqual(
            missing, {}, "a table nobody writes or nobody reads is built and forgotten"
        )


if __name__ == "__main__":
    unittest.main()
