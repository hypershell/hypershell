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
#   destination
#          The same run with task.output set to a file:// template: every file is stored, sharded,
#          under its expansion, every row records the stored path, the spool is kept, and the
#          binary task reads back unchanged. A destination with an unknown scheme stops the run
#          before any task is submitted (exit status 3).
#   keep   The destination run with task.spool_keep = 0: every file is stored and recorded, the
#          spool holds no file once the run ends, and the binary task reads back from its copy.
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
    destination)
        HYPERSHELL_TASK_OUTPUT="file://$PWD/out/{group}/"
        export HYPERSHELL_TASK_OUTPUT
        run_tasks
        stored="$(find out/0 -type f | wc -l)"
        [ "$stored" -eq 903 ] || fail "expected 903 stored files, found $stored"
        files="$(find "$spool" -type f | wc -l)"
        [ "$files" -eq 903 ] || fail "expected 903 spool files kept, found $files"
        check_fanout out/0
        elsewhere="$(hs list outpath errpath csvpath -f plain | tr '\t' '\n' | grep -cv "^$PWD/out/0/")" || true
        [ "$elsewhere" -eq 0 ] || fail "$elsewhere recorded paths are not under the destination"
        check_binary
        HYPERSHELL_TASK_OUTPUT="ftp://nowhere/" hs cluster tasks.in --capture > refused.out 2>&1 && status=0 || status=$?
        [ "$status" -eq 3 ] || fail "an unknown scheme exited $status, not 3"
        grep -q 'Bad task.output destination' refused.out || fail "the refusal does not name task.output"
        [ "$(hs list --count)" -eq 301 ] || fail "a refused run submitted tasks"
        echo "capture_drive destination: OK (903 files stored under out/0, spool kept, bad scheme exit 3)"
        ;;
    keep)
        HYPERSHELL_TASK_OUTPUT="file://$PWD/out/{group}/"
        HYPERSHELL_TASK_SPOOL_KEEP=0
        export HYPERSHELL_TASK_OUTPUT HYPERSHELL_TASK_SPOOL_KEEP
        run_tasks
        stored="$(find out/0 -type f | wc -l)"
        [ "$stored" -eq 903 ] || fail "expected 903 stored files, found $stored"
        files="$(find "$spool" -type f | wc -l)"
        [ "$files" -eq 0 ] || fail "expected an empty spool, found $files files"
        elsewhere="$(hs list outpath errpath csvpath -f plain | tr '\t' '\n' | grep -cv "^$PWD/out/0/")" || true
        [ "$elsewhere" -eq 0 ] || fail "$elsewhere recorded paths are not under the destination"
        check_binary
        echo "capture_drive keep: OK (903 files stored under out/0, spool emptied)"
        ;;
    *)
        fail "unknown mode"
        ;;
esac
