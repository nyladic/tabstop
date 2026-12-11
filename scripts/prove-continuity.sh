#!/bin/bash
# Prove that a project moved with `tabstop export` and `tabstop import` resumes the same on a second
# machine. Machine A and machine B are two scratch HOME folders. Nothing outside the scratch folder
# is read or written: not the real store, not ~/.claude, not ~/.codex.
#
#   scripts/prove-continuity.sh            prove it, print PROVED, exit 0
#   KEEP=1 scripts/prove-continuity.sh     keep the scratch folder and print where it is
#
# It exits nonzero on any difference. PROVE_BREAK=<what> makes the run skip one step on purpose, so a
# test can see the proof fail: "import" (B never imports), "accept" (B never accepts the rule).
set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SRC=$HERE/src
BREAK=${PROVE_BREAK:-}

WORK=$(mktemp -d "${TMPDIR:-/tmp}/prove-continuity.XXXXXX") || exit 2
cleanup() { [ "${KEEP:-}" = 1 ] && echo "kept $WORK" || rm -rf "$WORK"; }
trap cleanup EXIT
trap 'exit 130' INT TERM

fail() { echo "FAILED: $*" >&2; exit 1; }

# The machines never run the codex of the host. `install --codex` starts `codex app-server` to
# record trust, and a real one makes its own state_5.sqlite in the machine's Codex home, with its
# own table layout, at a moment the proof does not control. A stand-in that refuses is first on the
# path, so install says the hooks are not trusted yet, which is all the proof needs.
mkdir -p "$WORK/bin" && printf '#!/bin/sh\nexit 1\n' >"$WORK/bin/codex" && chmod +x "$WORK/bin/codex" \
  || exit 2

# One machine = one HOME, one store, one transcript folder, one Codex home. The user name differs.
machine() { # name user
  local dir=$WORK/$1
  mkdir -p "$dir/hm/$2/.codex/sessions" "$dir/store" "$dir/transcripts"
  echo "$dir"
}
A=$(machine A alice)
B=$(machine B bob_other)
C=$(machine C carol)
HOME_A=$A/hm/alice
HOME_B=$B/hm/bob_other
HOME_C=$C/hm/carol
PROJECT_A=$HOME_A/code/shop
PROJECT_B=$HOME_B/work/clones/shop      # another path, same folder name
PROJECT_C=$HOME_C/src/shop-renamed      # another folder name too, and no git remote
PASS=$WORK/passphrase
echo "scratch-passphrase-for-proof" >"$PASS"
chmod 600 "$PASS"

# run a command as machine $1 (a, b), in directory $2, with that machine's whole environment
as() { # machine cwd command...
  local m=$1 cwd=$2; shift 2
  local dir home
  case $m in a) dir=$A; home=$HOME_A ;; b) dir=$B; home=$HOME_B ;; c) dir=$C; home=$HOME_C ;; esac
  (
    cd "$cwd" || exit 97
    env -i PATH="$WORK/bin:$PATH" LANG=C.UTF-8 TZ=UTC HOME="$home" TMPDIR="${TMPDIR:-/tmp}" \
      TABSTOP_DB="$dir/store/tabstop.db" TABSTOP_TRANSCRIPTS="$dir/transcripts" \
      TABSTOP_READER=off CODEX_HOME="$home/.codex" PYTHONPATH="$SRC" NO_COLOR=1 \
      PYTHONDONTWRITEBYTECODE=1 "$@"
  )
}
tab() { local m=$1 cwd=$2; shift 2; as "$m" "$cwd" python3 "$HERE/tabstop.py" "$@"; }
# a command that needs a terminal for its input, as install does; $1 is what the person types
tty_tab() { local m=$1 cwd=$2 typed=$3; shift 3
  printf '%s\n' "$typed" | as "$m" "$cwd" python3 -c '
import os, pty, sys
sys.exit(os.waitstatus_to_exitcode(pty.spawn(sys.argv[1:])))' python3 "$HERE/tabstop.py" "$@"
}
hook() { # machine cwd event session [transcript]
  local m=$1 cwd=$2 event=$3 session=$4 transcript=${5:-}
  python3 -I - "$cwd" "$event" "$session" "$transcript" <<'PY' | tab "$m" "$cwd" "$event"
import json, sys
cwd, event, session, transcript = sys.argv[1:5]
data = {"session_id": session, "cwd": cwd, "hook_event_name": event}
if transcript:
    data["transcript_path"] = transcript
print(json.dumps(data))
PY
}

git_in() { git -C "$1" -c user.name=proof -c user.email=proof@example.invalid "${@:2}"; }

# a Claude Code session file with one typed prompt and one reply that ends in note lines
claude_session() { # machine session reply...
  local dir=$1 session=$2 folder=$3 cwd=$4 reply=$5
  mkdir -p "$dir/transcripts/$folder"
  python3 -I - "$dir/transcripts/$folder/$session.jsonl" "$session" "$cwd" "$reply" <<'PY'
import json, sys
path, session, cwd, reply = sys.argv[1:5]
rows = [
    {"type": "user", "uuid": session + "-1", "cwd": cwd, "timestamp": "2026-12-01T10:00:00Z",
     "turnOrigin": "human", "message": {"role": "user", "content": "carry on with checkout"}},
    {"type": "assistant", "uuid": session + "-2", "cwd": cwd, "timestamp": "2026-12-01T10:01:00Z",
     "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]}},
]
with open(path, "w") as out:
    for row in rows:
        out.write(json.dumps(row) + "\n")
PY
}

# a Codex session: a row in the session list and a rollout file with one reply that ends in notes
codex_session() { # codexhome cwd reply
  python3 -I - "$1" "$2" "$3" "$HERE/tests" <<'PY'
import sys
home, cwd, reply, tests = sys.argv[1:5]
sys.path.insert(0, tests)
import os
from pathlib import Path
os.environ.setdefault("TABSTOP_DB", os.devnull)
import codexfake as cf
home = Path(home)
cf.index(home, "state_5.sqlite")
cf.session(home, 7, cwd, [cf.context(cwd), cf.user_item("go on", "u1"), cf.agent_item(reply, "a1", "final_answer")])
PY
}

codex_empty() { python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import codexfake; from pathlib import Path; codexfake.index(Path(sys.argv[2]), "state_5.sqlite")' "$HERE/tests" "$1"; }

echo "== machine A: ${PROJECT_A#$WORK/}"
mkdir -p "$PROJECT_A" && git_in "$PROJECT_A" init -q -b main || fail "git init"
echo "checkout" >"$PROJECT_A/checkout.txt"
git_in "$PROJECT_A" add checkout.txt && git_in "$PROJECT_A" commit -q -m "feat: checkout page" || fail "commit"
tty_tab a "$PROJECT_A" y install --here --codex >"$WORK/install-a.out" 2>&1 \
  || { cat "$WORK/install-a.out" >&2; fail "install on A"; }
CLAUDE_REPLY=$'Wired the checkout page.\n\ntabstop now: Checkout page wired, payment step next.\ntabstop decided: The delivery fee is 40 rupees, because the owner asked for it.\ntabstop rule: Claude runs the tests before every commit.'
FOLDER_A=$(printf %s "$PROJECT_A" | sed "s#[^A-Za-z0-9]#-#g")   # how Claude Code names a project folder
claude_session "$A" sess-a1 "$FOLDER_A" "$PROJECT_A" "$CLAUDE_REPLY"
codex_session "$HOME_A/.codex" "$PROJECT_A" $'Looked at refunds.\n\ntabstop decided: Refunds go back to the original card, because it is simpler.'
hook a "$PROJECT_A" hook sess-a1 >/dev/null
# What the proof needs next is the stored facts, not a hook that finished in its seconds: a hook
# reads only until its deadline and leaves the rest to the next read, as it does for a person on a
# busy machine. So wait on the facts themselves. The Stop hook asks first, and when it ran out of
# time `tabstop read`, the reader with no deadline, stores what is left. Then say which fact is
# missing, in the proof's own words.
stored() { tab a "$PROJECT_A" status --all 2>/dev/null | grep -q "$1"; }
await_stored() { # pattern what
  local try
  for try in 1 2 3 4 5; do
    stored "$1" && return 0
    hook a "$PROJECT_A" stop sess-a1 "$A/transcripts/$FOLDER_A/sess-a1.jsonl" >/dev/null 2>&1
  done
  stored "$1" && return 0
  tab a "$PROJECT_A" read >/dev/null 2>&1
  stored "$1" && return 0
  fail "$2 never reached machine A's store, after five Stop hooks and an unhurried read"
}
await_stored "40 rupees" "the Claude reply's decision"
await_stored "Refunds go back" "the Codex session's decision"
tab a "$PROJECT_A" add decided "Prices are in rupees only" >/dev/null || fail "add"
tab a "$PROJECT_A" add decided "A note that was wrong" >/dev/null || fail "add"
SECRET="sk-live-$(printf '%s' abcdefghijklmnop12345678)"   # built at run time, never a literal token
# a secret is refused on its way in, so none can reach the file; a path in a note is cleaned
tab a "$PROJECT_A" add decided "Deploy with key $SECRET" >/dev/null 2>&1 && fail "a secret was stored"
tab a "$PROJECT_A" add decided "Config sits in $PROJECT_A/config.toml" >/dev/null 2>&1 || fail "add path note"
tab a "$PROJECT_A" todo add "Write the payment tests" >/dev/null || fail "todo add"
DONE_ID=$(tab a "$PROJECT_A" todo add "Ship the checkout" | sed -n 's/^Added \(t[0-9a-f]\{8\}\) .*/\1/p')
[ -n "$DONE_ID" ] || fail "no to-do ID"
tab a "$PROJECT_A" todo done "$DONE_ID" >/dev/null || fail "todo done"
WRONG=$(tab a "$PROJECT_A" status --json --all 2>/dev/null | python3 -I -c '
import json, sys
def walk(x):
    if isinstance(x, dict):
        if x.get("text", "").startswith("A note that was wrong") and "id" in x:
            print(x["id"]); return True
        return any(walk(v) for v in x.values())
    if isinstance(x, list):
        return any(walk(v) for v in x)
walk(json.load(sys.stdin))')
[ -n "$WRONG" ] && { tty_tab a "$PROJECT_A" y forget --yes "$WRONG" >/dev/null || fail "forget"; }

echo "== export from A"
tty_tab a "$PROJECT_A" "" export shop -o "$WORK/shop.tsb" --passphrase-file "$PASS" >"$WORK/export.out" 2>&1 || { cat "$WORK/export.out" >&2; fail "export"; }

echo "== machine B: ${PROJECT_B#$WORK/}"
mkdir -p "$(dirname "$PROJECT_B")"
git clone -q "$PROJECT_A" "$PROJECT_B" || fail "clone"
tty_tab b "$PROJECT_B" y install --here --codex >"$WORK/install-b.out" 2>&1 \
  || { cat "$WORK/install-b.out" >&2; fail "install on B"; }
codex_empty "$HOME_B/.codex"   # B has Codex too, with no session yet
hook b "$PROJECT_B" hook sess-b0 >/dev/null
if [ "$BREAK" != import ]; then
  tty_tab b "$PROJECT_B" yes import "$WORK/shop.tsb" --project shop --passphrase-file "$PASS" >"$WORK/import.out" 2>&1 \
    || { cat "$WORK/import.out"; fail "import"; }
fi
if [ "$BREAK" != accept ]; then
  for rule in $(tab b "$PROJECT_B" rules 2>/dev/null | grep -o '\br[0-9a-f]\{14\}\b' | sort -u); do
    tty_tab b "$PROJECT_B" y accept "$rule" >/dev/null || fail "accept $rule"
  done
fi

# What the next session sees: the start card (the SessionStart hook for a fresh session) and status.
# The only differences allowed between the two machines, each stated here and again in the output:
#   1. paths (the project folder and the home folder), and the folder name on a machine where the
#      project folder is called something else (the project is named by its folder),
#   2. the ID of an accepted rule, because accepting makes this machine's own rule with its own ID,
#   3. the "Your last messages" block and the footnote that counts Codex messages, because messages
#      never leave a machine.
norm() { # root home name -> stdin to stdout
  sed -e "s#$1#<ROOT>#g" -e "s#$2#<HOME>#g" -e "s#${3:-shop}#shop#g" | python3 -I -c '
import re, sys
out, skip, note = [], False, False
for line in sys.stdin:
    if line.startswith("Your last messages"):
        skip = True
        continue
    if skip and line.startswith("- "):
        continue
    skip = False
    if re.match(r"\d+ messages? from Codex sessions", line):
        note = True
        continue
    if note and line.strip():
        continue
    note = False
    line = re.sub(r"(\d{4}-\d\d-\d\d )\[fallback\] ", r"\1", line)
    out.append(re.sub(r"^(rule )r[0-9a-f]{14}", r"\1<RULE-ID>", line))
print("".join(out).rstrip("\n"))
'
}
card() { # a hook that ran out of time on a busy machine says so in one fixed sentence: ask again
  # Each ask is a new session, as a real start is: a hook answers one call once, so a repeated
  # session id would be a copy of the same call and stay silent.
  local try out sid
  for try in 1 2 3; do
    # A uuid, not $RANDOM or $BASHPID: bash 3.2 on macOS has no BASHPID, and subshells there
    # repeat the same $RANDOM, so two asks could share a session and the second stay silent.
    sid=$(python3 -I -c 'import uuid; print(uuid.uuid4().hex)')
    out=$(hook "$1" "$2" hook "sess-fresh-$sid-$try" | python3 -I -c '
import json, sys
print(json.load(sys.stdin)["hookSpecificOutput"]["additionalContext"])') || out=""
    case $out in "From Tabstop for"*) printf '%s\n' "$out"; return 0 ;; esac
  done
  printf '%s\n' "$out"
}

BAD=0
snap() { # machine project root home label name-shown-there: what a fresh session sees, normalised
  local m=$1 root=$2 home=$3 label=$4 name=$5
  { card "$m" "$root" | norm "$root" "$home" "$name"; } >"$WORK/card.$label"
  { tab "$m" "$root" status 2>&1 | norm "$root" "$home" "$name"; } >"$WORK/status.$label"
  { tab "$m" "$root" status --all 2>&1 | norm "$root" "$home" "$name"; } >"$WORK/all.$label"
}
compare() { # label other-letter other-root other-home other-name: A against another machine
  local label=$1 letter=${2:-B} root=${3:-$PROJECT_B} home=${4:-$HOME_B} name=${5:-shop} what
  snap a "$PROJECT_A" "$HOME_A" A shop
  snap "$(printf %s "$letter" | tr A-Z a-z)" "$root" "$home" "$letter" "$name"
  grep -q "Prices are in rupees only" "$WORK/card.A" && grep -q "<RULE-ID>" "$WORK/card.A" \
    || { head -c 700 "$WORK/card.A" >&2; echo >&2
         fail "machine A's card lacks its decision or its rule, so the proof would prove nothing"; }
  grep -q "40 rupees" "$WORK/all.A" || fail "machine A's status lacks the Claude session's decision"
  grep -q "Refunds go back" "$WORK/all.A" || fail "machine A's status lacks the Codex session's decision"
  for what in card status all; do
    if cmp -s "$WORK/$what.A" "$WORK/$what.$letter"; then
      echo "same  $label $what ($(wc -c <"$WORK/$what.A") bytes)"
    else
      echo "DIFFERENT  $label $what" >&2
      diff "$WORK/$what.A" "$WORK/$what.$letter" >&2
      BAD=1
    fi
  done
}

echo "normalised: paths, the ID of an accepted rule, how a note was filed, the Your last messages block and the Codex message count (messages never move)"
compare "first move,"

# the file holds no path, home folder or user name
python3 -I - "$SRC" "$WORK/shop.tsb" "$PASS" "$WORK" alice bob_other carol "$SECRET" <<'PY' || { echo "DIFFERENT  the export holds a path, a user name or a secret" >&2; BAD=1; }
import json, sys
sys.path.insert(0, sys.argv[1])
from tabstop.sync import bundle
with open(sys.argv[2], "rb") as file:
    body = bundle.decode(file.read(), open(sys.argv[3]).read().strip())
text = json.dumps(body)
for needle in sys.argv[4:]:
    if needle in text:
        sys.exit("the export holds " + needle)
print("same  export holds no project path, no user name and no planted key")
PY

# importing the same file twice changes nothing and says so
tty_tab b "$PROJECT_B" yes import "$WORK/shop.tsb" --project shop --passphrase-file "$PASS" >"$WORK/again.out" 2>&1
grep -q "Nothing in this file is new here" "$WORK/again.out" || { echo "DIFFERENT  second import was not a no-op" >&2; cat "$WORK/again.out" >&2; BAD=1; }
compare "second import,"

# A moves on: a new decision and another to-do closed. B imports the new file, then the OLD file again.
tab a "$PROJECT_A" add decided "Refund window is 14 days" >/dev/null || fail "add"
OPEN_ID=$(tab a "$PROJECT_A" todo add "Email the receipts" | sed -n 's/^Added \(t[0-9a-f]\{8\}\) .*/\1/p')
tab a "$PROJECT_A" todo done "$OPEN_ID" >/dev/null || fail "todo done"
tty_tab a "$PROJECT_A" "" export shop -o "$WORK/shop2.tsb" --passphrase-file "$PASS" >/dev/null 2>&1 || fail "second export"
tty_tab b "$PROJECT_B" yes import "$WORK/shop2.tsb" --project shop --passphrase-file "$PASS" >/dev/null 2>&1 || fail "second file import"
compare "newer file,"
tty_tab b "$PROJECT_B" yes import "$WORK/shop.tsb" --project shop --passphrase-file "$PASS" >"$WORK/older.out" 2>&1
grep -q "Nothing in this file is new here" "$WORK/older.out" || { echo "DIFFERENT  an older file was not a no-op" >&2; cat "$WORK/older.out" >&2; BAD=1; }
compare "older file over newer,"

# a third machine: another user, another folder name, no git remote, and the person names the project
mkdir -p "$(dirname "$PROJECT_C")" && cp -R "$PROJECT_A" "$PROJECT_C" && git_in "$PROJECT_C" remote remove origin 2>/dev/null
rm -rf "$PROJECT_C/.claude"
codex_empty "$HOME_C/.codex"
tty_tab c "$PROJECT_C" y install --here --codex >"$WORK/install-c.out" 2>&1 \
  || { cat "$WORK/install-c.out" >&2; fail "install on C"; }
hook c "$PROJECT_C" hook sess-c0 >/dev/null
tty_tab c "$PROJECT_C" yes import "$WORK/shop2.tsb" --project shop-renamed --passphrase-file "$PASS" >"$WORK/c.out" 2>&1 || { cat "$WORK/c.out"; fail "import on C"; }
for rule in $(tab c "$PROJECT_C" rules 2>/dev/null | grep -o '\br[0-9a-f]\{14\}\b' | sort -u); do
  tty_tab c "$PROJECT_C" y accept "$rule" >/dev/null || fail "accept $rule"
done
compare "other name, no remote," C "$PROJECT_C" "$HOME_C" shop-renamed

[ $BAD = 0 ] && echo "PROVED: B resumes with the same start card and status as A"
exit $BAD
