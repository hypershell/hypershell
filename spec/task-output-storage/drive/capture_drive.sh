#!/bin/sh
# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0
#
# CLI drive for captured output. Run it under .agents/factory/bin/temp_site.sh, which gives a
# throwaway site and makes it the working directory:
#
#   .agents/factory/bin/temp_site.sh sh "$PWD/spec/task-output-storage/drive/capture_drive.sh" MODE
#
# Modes:
#   file   300 tasks and one binary task under --capture --monitor: every file is in its shard, no
#          directory at the two shard levels holds more than 256 entries, and `hs info --stdout`
#          returns the binary task's bytes unchanged.
set -eu

mode="${1:-file}"
HYPERSHELL_LOGGING_LEVEL=WARNING
export HYPERSHELL_LOGGING_LEVEL

hs() { uv run --quiet hs "$@"; }
fail() { echo "capture_drive $mode: FAIL: $*" >&2; exit 1; }

lib="$(uv run --quiet python -c 'from hypershell.core.platform import default_path; print(default_path.lib)')"
spool="$lib/task"

# No directory at the top two levels under $1 holds more than 256 entries.
check_fanout() {
    root="$1"
    count="$(ls -A "$root" | wc -l)"
    [ "$count" -le 256 ] || fail "$root holds $count entries"
    for dir in "$root"/*/; do
        count="$(ls -A "$dir" | wc -l)"
        [ "$count" -le 256 ] || fail "$dir holds $count entries"
    done
}

# Run 300 echo tasks and one binary task under --capture --monitor (plus any options given).
run_tasks() {
    seq 300 | awk '{ print "echo task-" $1 }' > tasks.in
    cat >> tasks.in <<'TASK'
printf '\377\000binary\n'  # HYPERSHELL: binary
TASK
    printf '\377\000binary\n' > expected.bin
    hs cluster tasks.in -N4 --capture --monitor "$@"
    [ "$(hs list --count)" -eq 301 ] || fail "expected 301 tasks"
    [ "$(hs list --succeeded --count)" -eq 301 ] || fail "not every task succeeded"
}

# The binary task's output, read back by `hs info`, matches what it wrote.
check_binary() {
    id="$(hs list id -t binary -f plain)"
    hs info "$id" --stdout > actual.bin
    cmp expected.bin actual.bin || fail "hs info --stdout changed the binary output"
}

case "$mode" in
    file)
        run_tasks
        files="$(find "$spool" -type f | wc -l)"
        [ "$files" -eq 903 ] || fail "expected 903 spool files, found $files"
        flat="$(find "$spool" -maxdepth 1 -type f | wc -l)"
        [ "$flat" -eq 0 ] || fail "$flat files are not in a shard"
        check_fanout "$spool"
        check_binary
        top="$(ls -A "$spool" | wc -l)"
        echo "capture_drive file: OK (301 tasks, 903 files in $((top)) first-level shards)"
        ;;
    *)
        fail "unknown mode"
        ;;
esac
