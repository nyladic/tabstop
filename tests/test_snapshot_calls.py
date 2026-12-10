"""every production call of a folder/owner resolver names its store connection. `db=` is a
keyword every call in src/ must state (a connection, or an explicit `db=None` with a comment for
code that runs with no store snapshot), so
the SnapshotOpen guard always sees the connection. The functions keep `db` optional only because
older acceptance tests call them bare."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import unittest
from pathlib import Path

from readlib import new

RESOLVERS = {"attribute", "in_scope", "event_in_scope", "shut_out"}
SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"


class Calls(unittest.TestCase):
    @new
    def test_every_resolver_call_in_src_states_its_connection(self):
        missing = []
        for path in sorted(SRC.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(), str(path))):
                if not isinstance(node, ast.Call):
                    continue
                name = (
                    node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else getattr(node.func, "id", "")
                )
                if name in RESOLVERS and not any(k.arg == "db" for k in node.keywords):
                    missing.append(f"{path.relative_to(SRC)}:{node.lineno} {name}(...)")
        self.assertEqual(missing, [], "resolver calls without db=")

    @new
    def test_the_other_resolvers_run_only_where_no_snapshot_can_be_open(self):
        """Resolvers that take no connection (filesystem discovery, project_root, locate, owner
        walks) may be called only from the listed
        functions: scope management, ingest and admission, the uninstall listing, and the resolvers
        themselves. A new caller fails here until it
        either states a connection or is added with the reason it runs with no store snapshot."""
        bare = {
            "project_root",
            "locate",
            "git_root",
            "hold_owners",
            "maybe_holds",
            "owners_in_scope",
            "real_owners",
        }
        allowed = {
            ("core/projects.py", "stray_git"),  # names a stray repository for install and status
            (
                "cli/settings.py",
                "session_settings_files",
            ),  # the project root for the settings files
            ("cli/settings.py", "owned_settings_files"),  # the same, for the checkout it owns
            ("cli/commands/install.py", "take_out_session_copies"),  # a settings file, no snapshot
            ("cli/commands/install.py", "uninstalled_text"),
            ("cli/commands/install.py", "legacy_hook_folders"),  # looks in the project's folders
            ("cli/commands/install.py", "uninstall_targets"),
            ("cli/commands/install.py", "uninstall"),  # names the never-on project, no store open
            (
                "cli/commands/install.py",
                "ignored_folder",
            ),  # before install, its store already closed
            ("store/scope.py", "install_folders"),  # the project's root when no install is recorded
            ("store/scope.py", "scope_entries"),  # remove_scope's match, shared with was_on
            ("core/projects.py", "Facts.git_root"),
            ("core/projects.py", "attribute"),
            ("core/projects.py", "event_in_scope"),
            ("core/projects.py", "hold_owners"),
            ("core/projects.py", "maybe_holds"),
            ("core/projects.py", "project_root"),
            ("ingest/transcript.py", "_Pass.move"),  # the injected locate, moved out of scan_claude
            ("ingest/transcript.py", "_Pass.where"),  # the same injected locate, for a test folder
            ("ingest/transcript.py", "run_place"),  # a test run's folder, through that locate
            ("store/codex_store.py", "carried_state"),  # prepare_batch's fresh-scan locate, moved
            ("store/codex_store.py", "store_rejection"),  # commit's rejected-source insert, moved
            ("store/codex_store.py", "record_failure"),
            ("store/scope.py", "add_scope"),
            ("store/scope.py", "admit"),
            ("store/scope.py", "hooked_folders"),
            ("store/migrations.py", "normalize_stored"),
            ("store/scope.py", "readable"),
            ("store/scope.py", "remove_scope"),
        }
        needs_connection = {
            "folder_open",
            "real_folder",
            "snapshot_admits",
            "here_project",
            "session_context",
        }
        found, unstated = set(), []
        for path in sorted(SRC.rglob("*.py")):
            rel = str(path.relative_to(SRC))

            def walk(node, stack):
                for child in ast.iter_child_nodes(node):
                    inner = (
                        [*stack, child.name]
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                        else stack
                    )
                    if isinstance(child, ast.Call):
                        name = (
                            child.func.attr
                            if isinstance(child.func, ast.Attribute)
                            else getattr(child.func, "id", "")
                        )
                        if name in bare:
                            found.add((rel, ".".join(stack)))  # noqa: B023
                        if (
                            name in needs_connection
                            and child.args
                            and "db" not in ast.unparse(child.args[0])
                        ):
                            unstated.append(
                                f"{rel}:{child.lineno} {name}({ast.unparse(child.args[0])})"  # noqa: B023
                            )
                    walk(child, inner)

            walk(ast.parse(path.read_text(), str(path)), [])
        self.assertEqual(
            sorted(found - allowed), [], "a connection-less resolver is called from a new place"
        )
        self.assertEqual(unstated, [], "a folder resolver is not given a store connection first")


if __name__ == "__main__":
    unittest.main()
