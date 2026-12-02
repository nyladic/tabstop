#!/bin/sh
# Print the reading commands and the to-do list for one project and one agent from a store, so the
# output can be read line by line against format D. Usage: scripts/output-check.sh <store> <folder> [project]
# [agent id] [search words] [show id]. Give a COPY of a store as <store>, never your real one.
# Each command runs three ways at 80 columns, piped, with colour forced (a pseudo terminal at
# truecolor), and with NO_COLOR, and each output is saved in <folder> as <name>.<way>.txt.
set -eu
store=${1:?usage: output-check.sh <store> <folder> [project] [agent id] [search words] [show id]}
out=${2:?usage: output-check.sh <store> <folder> [project] [agent id] [search words] [show id]}
project=${3:-}
agent=${4:-}
words=${5:-the}
showid=${6:-}
here=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$out"
export TABSTOP_DB="$store" COLUMNS=80

run() { # name, then the arguments
  name=$1
  shift
  python3 "$here/tabstop.py" "$@" >"$out/$name.piped.txt" 2>&1 || true
  NO_COLOR=1 python3 "$here/tabstop.py" "$@" >"$out/$name.nocolor.txt" 2>&1 || true
  # a pseudo terminal makes the colour real, since colour is only drawn on a terminal
  COLORTERM=truecolor TERM=xterm-256color python3 - "$out/$name.colour.txt" "$here/tabstop.py" "$@" <<'PY' || true
import os, pty, sys
target, *command = sys.argv[1:]
chunks = []
def read(fd):
    data = os.read(fd, 65536)
    chunks.append(data)
    return data
pty.spawn([sys.executable, *command], read)
open(target, "wb").write(b"".join(chunks).replace(b"\r\n", b"\n"))
PY
}

run overview
if [ -n "$project" ]; then
  run status status "$project"
  run status-all status "$project" --all
  run check check "$project"
  run agents agents "$project"
  run search search --all $words
  run todo todo --project "$project"
  run todo-done todo --done --project "$project"
fi
if [ -n "$agent" ]; then
  run resume resume "$agent"
fi
if [ -n "$showid" ]; then
  run show show "$showid"
fi
echo "saved in $out"
