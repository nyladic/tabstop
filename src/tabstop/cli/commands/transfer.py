"""`tabstop export` and `tabstop import` move one project's notes to another machine in an encrypted
file, and `tabstop rules` and `tabstop accept` decide what to do with the rules that arrive. No
network is used and no model is called."""

import os
import re
import sys
from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.commands.edit import agreed
from tabstop.cli.commands.todo import find_target, read_if_on, target_of
from tabstop.cli.output import fail, say
from tabstop.core import isotime, projects, todorules
from tabstop.core import view as views
from tabstop.core.projects import project_id
from tabstop.render import text
from tabstop.store import actions as store_actions
from tabstop.store import addnote, peer
from tabstop.store.importfiles import scrub_imports
from tabstop.store.transactions import writing
from tabstop.sync import bundle, cipher, device, importing, items, signing

NOTHING = "Nothing was changed."
KEEP = "Keep it somewhere safe. Without the passphrase the file cannot be opened."


def read_secret(prompt: str) -> str:
    """Read one line from the terminal with nothing shown as it is typed."""
    try:
        import termios
    except ImportError:  # Windows has no termios, and getpass hides what is typed there
        import getpass

        return getpass.getpass(prompt)
    stream = sys.stdin
    saved = None
    try:
        saved = termios.tcgetattr(stream.fileno())
        hidden = list(saved)
        hidden[3] &= ~termios.ECHO
        termios.tcsetattr(stream.fileno(), termios.TCSADRAIN, hidden)
    except (OSError, ValueError, termios.error):
        saved = None
    try:
        # Echo goes off before the prompt shows, as getpass does, so an answer typed or pasted
        # the moment the prompt appears is never shown. The prompt sits inside the try, so echo
        # comes back even when showing it fails.
        emit.err(prompt, end="", flush=True)
        line = stream.readline()
    finally:
        if saved is not None:
            termios.tcsetattr(stream.fileno(), termios.TCSADRAIN, saved)
            emit.err("")
    if not line:
        fail("No passphrase was given", NOTHING, code=1)
    return line.rstrip("\r\n")


def passphrase_for_export(options, age) -> tuple[str, bool]:
    """The passphrase to use and whether it was made here, so it is printed once."""
    if options.passphrase_file:
        secret = from_file(options.passphrase_file)
        generated = False
    elif options.type_passphrase:
        secret = read_secret("Passphrase? ")
        if read_secret("Again? ") != secret:
            fail("The two passphrases are not the same", NOTHING, code=1)
        generated = False
    else:
        return age.generate_passphrase(), True
    if len(secret) < age.MIN_PASSPHRASE:
        fail(
            f"That passphrase has {len(secret)} characters, and Tabstop needs at least "
            f"{age.MIN_PASSPHRASE}",
            "Use --generate-passphrase to have one made for you. " + NOTHING,
            code=1,
        )
    return secret, generated


def from_file(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as file:
            return file.read().rstrip("\r\n")
    except (OSError, UnicodeDecodeError):
        fail("Tabstop cannot read the passphrase file", NOTHING, code=1)


def missing() -> None:
    fail("This needs the cryptography package", "Run uv tool install 'tabstop[sync]'.", code=1)


def output_path(options) -> str:
    chosen = options.output or f"tabstop-{datetime.now(timezone.utc):%Y-%m-%d}.tsb"
    if os.path.lexists(chosen) and not options.overwrite:
        fail(
            f"{text.home_path(chosen)} already exists",
            "Choose another name with -o, or replace it with --overwrite. " + NOTHING,
            code=1,
        )
    return chosen


def write_file(path: str, data: bytes, overwrite: bool) -> None:
    """The file at `path`, whole or not at all: written beside it at mode 0600, then put in place
    in one step."""
    folder = os.path.dirname(os.path.abspath(path))
    temp = os.path.join(folder, f".tabstop-export-{os.getpid()}-{os.urandom(4).hex()}.tmp")
    try:
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if overwrite:
            os.replace(temp, path)
        else:
            os.link(temp, path)  # fails if the name appeared meanwhile, and never replaces
    except OSError:
        fail("Tabstop could not write the file", NOTHING, code=1)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


DRIVE = re.compile(r"^[a-z]:", re.I)


def plain_name(root: str) -> str:
    """The folder name of a project, and only that, for the file. A name with a separator or a drive
    prefix could be read as a path, so it is refused."""
    name = projects.base_name(root)
    if not name or "/" in name or "\\" in name or DRIVE.match(name):
        fail(
            "This project's folder name could be read as a path, so it cannot go in a file",
            "Rename the folder, then export again. Nothing was written.",
            code=1,
        )
    return name


def export(db, options) -> None:
    """`tabstop export [project]`."""
    try:
        age = cipher.get()
    except cipher.Unavailable:
        fail("This install cannot encrypt a bundle", "Run uv tool install 'tabstop[sync]'.", code=1)
    secret, generated = passphrase_for_export(options, age)
    path = output_path(options)
    where = target_of(db, options.project or "", "export")
    try:
        found, made = device.load_or_create()
    except signing.Missing:
        missing()
    except device.Damaged:
        fail("This device's key folder is not one Tabstop made", "Nothing was written.", code=1)
    collected = read_if_on(
        db,
        where,
        lambda: items.collect(db, where.project, found, items.project_folders(where.root)),
    )
    project = {"id": project_id(where.root), "name": plain_name(where.root)}
    try:
        data = bundle.encode_or_invalid(collected.items, project, found, secret)
    except (age.MissingDependency, signing.Missing):
        missing()
    except age.AgeError:
        fail("Tabstop could not encrypt the file", NOTHING, code=1)
    except bundle.TooBig:
        fail(bundle.TOO_BIG, "Nothing was written.", code=1)
    if isinstance(data, bundle.Invalid):
        step = (
            f"Run {text.printable(data.remedy)} to remove it, then export again. "
            if data.remedy
            else ""
        )
        fail(
            f"{text.printable(data.label)} cannot go in the file because {data.why}",
            step + "Nothing was written.",
            code=1,
        )
    write_file(path, data, options.overwrite)
    say(f"Exported {text.printable(where.name)} to {text.home_path(os.path.abspath(path))}.")
    say(
        f"{text.counted(collected.notes, 'note')}, {text.counted(collected.rules, 'rule')}, "
        f"{text.counted(collected.erases, 'erase')} and "
        f"{text.counted(collected.todos, 'to-do item')}."
    )
    if made:
        say(
            f"Made this device's keys in {text.home_path(str(device.sync_dir()))}. They only sign "
            "the file, and no key leaves this machine."
        )
    if generated:
        say(f"The passphrase is {secret}")
        say(KEEP)


def refused() -> None:
    """End with the fixed sentence for the kind of refusal being handled."""
    kind = sys.exc_info()[0]
    names: dict[object, str] = {
        bundle.TooHeavy: bundle.HEAVY,
        bundle.Newer: bundle.NEWER,
    }
    problem = names.get(kind, bundle.CANNOT_OPEN)
    fail(problem, NOTHING, code=1)


def decode_file(options):
    """The checked body of the file, or an end with the fixed sentence."""
    try:
        with open(options.file, "rb") as file:
            data = file.read(bundle.MAX_FILE_BYTES + 1)
    except OSError:
        fail("Tabstop cannot read that file", NOTHING, code=1)
    secret = (
        from_file(options.passphrase_file)
        if options.passphrase_file
        else read_secret("Passphrase? ")
    )
    try:
        age = cipher.get()
    except cipher.Unavailable:
        fail("This install cannot open a bundle", "Run uv tool install 'tabstop[sync]'.", code=1)
    try:
        return bundle.decode(data, secret)
    except bundle.Refused:
        refused()
    except (signing.Missing, age.MissingDependency):
        missing()


SOURCE = re.compile(r"^p[0-9a-f]{8}$")


def source_of(body: dict) -> tuple[str, str]:
    """(the device that made the file, that device's ID for the project), or an end. Only a file
    with both can be linked to a project here."""
    project = body["project"]
    device = body["device"].get("id") if isinstance(body["device"], dict) else None
    source = project.get("id") if isinstance(project, dict) else None
    if not (isinstance(device, str) and isinstance(source, str) and SOURCE.match(source)):
        fail("This file does not say which project it came from", NOTHING, code=1)
    return device, source


def target_project(db, body: dict, named: str) -> tuple[str, str, str, tuple[str, str, str]]:
    """The project here that the bundle's project is, as (id, folder, shown name, link), where the
    link is (device, source project, the project it pointed to when this looked, or empty). Only
    `--project` or a link made by it chooses, never a git remote, a name or a folder, and
    `--project` always wins: the person is shown the target and types yes before the link moves."""
    device, source = source_of(body)
    held = peer.linked_project(db, device, source)
    link = (device, source, held)
    came = text.printable(str(body["project"].get("name") or "a project"))[:80]
    if named:
        where = find_target(db, named, "import")
        return where.project, where.root, where.name, link
    if not held:
        fail(
            f"This file came from the project {came}, and it is not linked to a project here",
            "Say which with tabstop import FILE --project NAME. " + NOTHING,
            code=1,
        )
    seen = views.view(db, datetime.now(timezone.utc))
    root = views.visible_roots(db, seen).get(held)
    if not root:
        fail(
            f"This file's project {came} is linked to a project that Tabstop is not on for here",
            "Turn Tabstop on there, or say which with --project NAME. " + NOTHING,
            code=1,
        )
    return held, root, seen.names.get(held) or projects.base_name(root), link


def preview(db, plan: importing.Plan, body: dict, name: str, root: str) -> None:
    project = body["project"] if isinstance(body["project"], dict) else {}
    held = text.printable(str(project.get("name") or "a project"))
    say(f"This file holds {held}.")
    say(f"It maps to {text.printable(name)} at {text.home_path(root)}.")
    parts = [
        text.counted(len(plan.notes), "note"),
        text.counted(len(plan.rules), "rule") + " as a suggestion" * bool(plan.rules),
        text.counted(len(plan.fresh_tombstones), "erase"),
        text.counted(len(plan.todos_new) + len(plan.todos_changed), "to-do item"),
    ]
    say(f"Importing adds {', '.join(parts[:-1])} and {parts[-1]}.")
    changes = {
        "marks done": sum(one["action"] == "done" for one in plan.actions),
        "reopens": sum(one["action"] == "reopen" for one in plan.actions),
        "forgets": sum(one["action"] == "forget" for one in plan.actions),
        "unforgets": sum(one["action"] == "unforget" for one in plan.actions),
    }
    shown = [f"{verb} {text.counted(count, 'note')}" for verb, count in changes.items() if count]
    if shown:
        say(f"It also {', '.join(shown)}.")
    if (
        not (
            plan.notes
            or plan.rules
            or plan.fresh_tombstones
            or plan.todos_new
            or plan.todos_changed
        )
        and not plan.actions
    ):
        say("Nothing in this file is new here.")
    reached = set().union(*(plan.reach[one["ref"]] for one in plan.fresh_tombstones))
    blanked = sorted(store_actions.accepted_copies(db, reached))
    if blanked:
        named = ", ".join(text.printable(one) for one in blanked)
        rules_word = text.counted(len(blanked), "rule")
        say(f"It also blanks the {rules_word} you accepted from them, {named}.")
    if plan.rules:
        say("A rule from a file never binds a session until you accept it with tabstop accept.")
    for count, reason in (
        (plan.skipped_erased, "skipped, erased here"),
        (plan.already, "skipped, already here"),
        (plan.refused, "skipped, no readable words"),
    ):
        if count:
            say(f"{text.counted(count, 'note')} {reason}.")
    if plan.todos_skipped:
        say(f"{text.counted(plan.todos_skipped, 'to-do item')} skipped.")
    if plan.foreign:
        say(f"{text.counted(plan.foreign, 'item')} named a note of another project, left alone.")


def moved_link(db, link, project: str, name: str) -> None:
    """Say, before the question, that a yes moves an existing link, and that what was imported by
    it stays where it is."""
    old = link[2]
    if not old or old == project:
        return
    seen = views.view(db, datetime.now(timezone.utc))
    before = text.printable(seen.names.get(old) or "another project")
    say(
        f"This moves the link from {before} to {text.printable(name)}. "
        f"Notes already imported stay in {before}."
    )


def import_(db, options) -> None:
    """`tabstop import FILE`."""
    body = decode_file(options)
    project, root, name, link = target_project(db, body, options.project or "")
    try:
        plan = importing.plan_import(db, body, project, root)
    except bundle.Refused:
        refused()
    preview(db, plan, body, name, root)
    moved_link(db, link, project, name)
    try:
        answer = emit.ask("Type yes to import it? ")
    except EOFError:
        answer = ""
    if answer.strip() != "yes":
        emit.line()
        say(NOTHING)
        return
    previewed, plan = plan, importing.plan_import(db, body, project, root)
    try:
        written = importing.apply_unless_raced(
            db,
            plan,
            root,
            datetime.now(timezone.utc).isoformat(),
            scrub_imports,
            link,
            expected=previewed,
        )
    except importing.PlanChanged:  # what is written is what the person saw, or nothing is
        fail(
            "This store changed while you were deciding, so the import is not what you saw",
            "Run the import again. " + NOTHING,
            code=1,
        )
    except importing.LinkChanged:
        fail(
            "Another import moved this file's link to another project while you were deciding",
            "Run the import again. " + NOTHING,
            code=1,
        )
    else:
        if not written:
            fail(
                "Another import wrote some of the same items while you were deciding",
                "Run the import again. " + NOTHING,
                code=1,
            )
    say(
        f"Imported into {text.printable(name)}. It added {text.counted(len(plan.notes), 'note')}, "
        f"{text.counted(len(plan.rules), 'rule')} kept as a suggestion, "
        f"{text.counted(len(plan.fresh_tombstones), 'erase')}, "
        f"{text.counted(len(plan.todos_new) + len(plan.todos_changed), 'to-do item')}."
    )
    if plan.rules:
        say("Look at the suggested rules with tabstop rules.")


def rules(db, options) -> None:
    """`tabstop rules [project]`: the rules that came from a file and wait for a yes."""
    where = target_of(db, options.project or "", "rules")
    rows = read_if_on(
        db,
        where,
        lambda: db.execute(
            "SELECT * FROM peer_notes WHERE project = ? AND state = 'suggested' AND text != '' "
            "ORDER BY at, ref",
            (where.project,),
        ).fetchall(),
    )
    if not rows:
        say(f"{text.printable(where.name)} has no suggested rules.")
        return
    say(
        f"Suggested rules for {text.printable(where.name)}. They came from a file, so none binds "
        "a session until you accept it."
    )
    for row in rows:
        emit.line(f"{row['ref']}  {text.note_text(row['text'])}")
        emit.line(
            "  from device "
            f"{text.printable(row['origin_device'][:8])}, {text.printable(row['origin_tool'])}, "
            f"session {text.printable(row['origin_session'])}"
        )
    say(f"Accept one with tabstop accept {rows[0]['ref']}.")


def written_at(at: str) -> datetime:
    """When the accepted rule was written, which the file says, so the rule reads the same here as
    on the machine it came from. Never later than now, and now when the time cannot be read."""
    now = datetime.now(timezone.utc)
    try:
        then = isotime.parse(at)
    except ValueError:
        return now
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return min(then, now)


def accept(db, options) -> None:
    """`tabstop accept ID`: make a suggested rule one of this project's own rules."""
    row = db.execute(
        "SELECT * FROM peer_notes WHERE ref = ? AND state = 'suggested' AND text != ''",
        (options.id.strip(),),
    ).fetchone()
    seen = views.view(db, datetime.now(timezone.utc))
    root = dict(views.visible_roots(db, seen)).get(row["project"]) if row else None
    if row is None or not root:
        fail("No suggested rule has that ID", "Run tabstop rules to see them.", code=2)
    clean, why = todorules.note_text(row["text"], "rule")
    if why:
        fail(f"That rule was refused because {why}", NOTHING, code=2)
    described = f"rule {row['ref']}, {text.note_text(clean)}"
    if not agreed("accept", described, options.yes):
        return
    with writing(db):
        # the person's yes was for the text shown: an erase since then, or any change, ends it
        if not peer.still_suggested(db, row):
            fail(
                "That rule was erased or changed while you were deciding",
                "Nothing was added. Run tabstop rules to see what is left.",
                code=2,
            )
        own = addnote.record(db, root, "rule", clean, todorules.who(), written_at(row["at"]))
        peer.mark_accepted(db, row["ref"], row["project"], own)
    say(f"Accepted rule {row['ref']}. It is now one of this project's own rules.")
