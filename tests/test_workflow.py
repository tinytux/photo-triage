"""Workflow tests use disposable archives; no real Docker services or browsers."""

import json
import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import signal
import subprocess
import time
import unittest

import test_regressions as fixtures


class WorkflowTests(unittest.TestCase):
    setUp = fixtures.RegressionTests.setUp
    bash = fixtures.RegressionTests.bash

    def prepare_stack(self):
        """Fake daemon state, while keeping filesystem operations real."""
        containers = [
            {"Service": service, "State": "running", "Health": "healthy"}
            for service in ("immich-server", "immich-machine-learning", "redis", "database")
        ]
        (self.root / "containers.json").write_text(json.dumps(containers))
        return '''
mkdir -p "$STACKS_DIR/2023"
touch "$STACKS_DIR/2023/.env"
remember_year 2023 "$PWD/archive/2023"
stack_photo_path() { printf '%s\\n' "$PWD/archive/$1"; }
docker() { printf 'docker %s\\n' "$*" >> "$PWD/events"; }
compose() {
  local year=$1; shift
  printf 'compose %s %s\\n' "$year" "$*" >> "$PWD/events"
  case "$*" in
    'ps --all --format json') cat "$PWD/containers.json" ;;
    stop) printf '[]\\n' > "$PWD/containers.json" ;;
  esac
}
port_in_use() { return 1; }
wait_for_server() { :; }
configure_immich() { echo configure >> "$PWD/events"; }
verified_library() { echo library; }
show_import_status() { echo 'Import scan status'; }
sync_favorites() { printf 'favorites %s %s\\n' "$1" "$2" >> "$PWD/events"; }
ensure_year_safety() { echo safety >> "$PWD/events"; }
collect_trash_plan() { jq -cn --arg root "$2" '{version:1,photoPath:$root,complete:false,entries:[]}' > "$3"; }
open_browser() { echo browser >> "$PWD/events"; }
'''

    def test_noninteractive_help_and_guide(self):
        result = self.bash('main')
        self.assertIn("guided workflow", result.stdout)
        self.assertIn("review <year>", result.stdout)
        result = self.bash('main guide', success=False)
        self.assertIn("needs a terminal", result.stderr)
        self.assertFalse((self.tool / ".photo-triage.json").exists())

    def test_unexpected_arguments_fail_before_dispatch(self):
        commands = [
            "help extra", "stop-all extra", "destroy 2023 --yes extra",
            "review 2023 --session extra", "diff 2023 --baseline extra",
            "logs 2023 immich-server extra",
        ] + [f"{command} 2023 --typo" for command in (
            "open", "rescan", "sync-favorites", "stop", "down", "status",
            "snapshot", "snapshots",
        )]
        for command in commands:
            with self.subTest(command=command):
                result = self.bash('''
with_year_lock() { touch unexpected; }
cmd_open() { touch unexpected; }
cmd_status() { touch unexpected; }
cmd_snapshots() { touch unexpected; }
cmd_logs() { touch unexpected; }
cmd_review() { touch unexpected; }
cmd_diff() { touch unexpected; }
''' + f'if main {command}; then exit 99; fi')
                self.assertIn("Unexpected arguments", result.stderr)
                self.assertFalse((self.root / "unexpected").exists())

    def test_guide_navigates_review_and_returns_to_years(self):
        script = self.prefix + '''
is_interactive() { return 0; }
remember_root "$PWD/archive"
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
cmd_review() { printf 'REVIEW %s\\n' "$*"; }
cmd_guide
'''
        result = subprocess.run(
            ["bash", "-c", script], cwd=self.root, input="oops\n2\n1\n2\n1\n0\n0\n0\n",
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Enter a number", result.stdout)
        self.assertIn("REVIEW 2023", result.stdout)
        self.assertGreaterEqual(result.stdout.count("Choose a year:"), 2)

    def test_guide_dispatches_each_workflow_and_continues_after_failure(self):
        script = self.prefix + '''
is_interactive() { return 0; }
remember_root "$PWD/archive"
guide_action() { printf 'ACTION %s %s\\n' "$1" "$2"; [[ "$2" != 1 ]]; }
cmd_guide
'''
        result = subprocess.run(
            ["bash", "-c", script], cwd=self.root,
            input="1\n1\n1\n0\n0\n2\n1\n1\n0\n0\n3\n1\n3\n0\n0\n0\n",
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for action in ('ACTION 2023 1', 'ACTION 2023 6', 'ACTION 2023 7'):
            self.assertIn(action, result.stdout)
        self.assertIn('Action failed', result.stderr)

    def test_discovery_and_all_year_states(self):
        result = self.bash('''
remember_root "$PWD/archive"
mkdir -p archive/2024 "$STACKS_DIR/2025" "$SNAPSHOTS_ROOT/2026"
remember_year 2024 "$PWD/archive/2024" true
remember_year 2025 "$PWD/archive/2025"
remember_year 2026 "$PWD/archive/2026"
mkdir -p "$SNAPSHOTS_ROOT/2027" # an abandoned operation lock is not a year
[[ $(year_state 2023) == New ]]
[[ $(year_state 2024) == Finished ]]
[[ $(year_state 2025) == Unavailable ]]
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
[[ $(year_state 2023) == Paused ]]
discover_years
''')
        self.assertEqual(result.stdout.splitlines(), ["2023", "2024", "2025", "2026"])

    def test_running_and_unavailable_daemon_states(self):
        self.bash(self.prepare_stack() + '''
[[ $(year_state 2023) == Running ]]
compose() { return 1; }
[[ $(year_state 2023) == Unavailable ]]
''')

    def test_remembered_root_handles_literal_characters(self):
        root = self.root / 'archive $literal "quotes" \'single : colon'
        root.mkdir()
        self.bash(f'remember_root {shlex.quote(str(root))}\n[[ $(archive_root) == {shlex.quote(str(root))} ]]')
        self.assertEqual(json.loads((self.tool / ".photo-triage.json").read_text())["archiveRoot"], str(root))

    def test_root_conflict_fails_before_snapshot_or_setup(self):
        result = self.bash(self.prepare_stack() + '''
mkdir -p other/2023
cmd_start 2023 --root "$PWD/other"
''', success=False)
        self.assertIn("original archive root", result.stderr)
        self.assertEqual(list((self.tool / "snapshots" / "2023").glob("[0-9]*")), [])
        self.assertFalse((self.root / "events").exists())

    def test_repeated_start_reuses_verified_healthy_stack(self):
        result = self.bash(self.prepare_stack() + '''
touch "$STACKS_DIR/2023/.configured"
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
remember_year 2023 "$PWD/archive/2023" true
cmd_start 2023
cmd_start 2023 --open
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
jq -e '.finished == false' "$(workflow_file 2023)" >/dev/null
''')
        self.assertEqual(result.stdout.count("Reusing the running"), 2)
        events = (self.root / "events").read_text()
        self.assertNotIn("configure", events)
        self.assertNotIn("up -d", events)
        self.assertEqual(events.count("browser"), 1)
        self.assertEqual(events.count("safety"), 2)

    def test_stopped_start_snapshots_and_failed_setup_can_retry(self):
        result = self.bash(self.prepare_stack() + '''
printf '[]' > "$PWD/containers.json"
touch "$STACKS_DIR/2023/.configured" # a previous successful session
configure_immich() { echo 'simulated setup failure' >&2; return 1; }
if cmd_start 2023; then exit 90; fi
[[ ! -f "$STACKS_DIR/2023/.configured" ]]
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
configure_immich() { echo configure >> "$PWD/events"; }
cmd_start 2023
[[ -f "$STACKS_DIR/2023/.configured" ]]
[[ $(completed_snapshots 2023 | wc -l) == 2 ]]
''')
        self.assertIn("Start failed", result.stderr)
        self.assertIn("Server ready", result.stdout)

    def test_running_but_unverified_stack_retries_setup(self):
        self.bash(self.prepare_stack() + '''
touch "$STACKS_DIR/2023/.configured"
verified_library() { return 1; }
cmd_start 2023
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
''')
        self.assertIn("configure", (self.root / "events").read_text())

    def test_preflight_failures_do_not_create_configuration(self):
        for failure in ("docker", "storage", "port"):
            with self.subTest(failure=failure):
                hook = {
                    "docker": "docker() { return 1; }",
                    "storage": "docker() { :; }; writable_location() { return 1; }",
                    "port": "docker() { :; }; port_in_use() { return 0; }",
                }[failure]
                self.bash(hook + '\ncmd_start 2023 --root "$PWD/archive"', success=False)
                self.assertFalse((self.tool / "stacks" / "2023" / ".env").exists())
                self.assertFalse((self.tool / "snapshots" / "2023" / ".workflow.json").exists())

    def test_missing_dependency_is_actionable(self):
        result = self.bash('require_tools definitely_not_a_photo_triage_tool', success=False)
        self.assertIn("Install it, then retry", result.stderr)

    def test_browser_failure_is_a_successful_fallback(self):
        result = self.bash('''
xdg-open() { return 1; }
open() { return 1; }
open_browser http://localhost:2023
''')
        self.assertIn("Open this address", result.stdout)

    def test_browser_child_cannot_keep_the_year_locked(self):
        self.bash('''
xdg-open() { sleep 30 & printf '%s\\n' "$!" > "$PWD/browser.pid"; }
trap 'if [[ -f browser.pid ]]; then kill "$(cat browser.pid)" 2>/dev/null || true; fi' EXIT
with_year_lock 2023 open_browser http://fixture
with_year_lock 2023 true
''')

    def test_review_defaults_to_all_sessions_and_counts(self):
        result = self.bash('''
remember_year 2023 "$PWD/archive/2023"
first=$(take_snapshot 2023 "$PWD/archive/2023")
rm archive/2023/keep.jpg
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
printf 'sidecar' > archive/2023/new.xmp
cmd_review 2023
echo SESSION
cmd_review 2023 --session
''')
        baseline, session = result.stdout.split("SESSION\n")
        self.assertIn("Deleted: 1 | Modified: 0 | Added: 1", baseline)
        self.assertIn("keep.jpg", baseline)
        self.assertIn("Deleted: 0 | Modified: 0 | Added: 1", session)
        self.assertNotIn("keep.jpg", session)

    def test_review_detects_same_size_same_timestamp_edits(self):
        self.bash('''
first=$(take_snapshot 2023 "$PWD/archive/2023")
printf 'different shot' > archive/2023/keep.jpg
touch -r "$first/keep.jpg" archive/2023/keep.jpg
collect_changes "$PWD/archive/2023" "$first"
[[ ${#MODIFIED_FILES[@]} == 1 && ${MODIFIED_FILES[0]} == keep.jpg ]]
''')

    def test_change_collection_preserves_unusual_filenames(self):
        names = ["two words.jpg", "nested/line\nbreak.jpg", r"literal\#012 $'\".jpg", "--leading.jpg", "tab\tname.jpg", "ユニコード.jpg"]
        (self.live / "keep.jpg").unlink()
        for name in names:
            file = self.live / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("photo")
        script = self.prefix + '''
first=$(take_snapshot 2023 "$PWD/archive/2023")
find archive/2023 -type f -delete
collect_changes "$PWD/archive/2023" "$first"
printf '%s\\0' "${DELETED_FILES[@]}"
'''
        result = subprocess.run(["bash", "-c", script], cwd=self.root, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = result.stdout.decode().rstrip("\0").split("\0")
        self.assertCountEqual(actual, names)

    def test_restore_independent_copy_and_snapshot_only_recovery(self):
        result = self.bash('''
remember_year 2023 "$PWD/archive/2023" true
first=$(take_snapshot 2023 "$PWD/archive/2023")
rm archive/2023/keep.jpg
cmd_restore 2023 --yes -- keep.jpg
[[ $(cat archive/2023/keep.jpg) == 'original photo' ]]
[[ ! "$first/keep.jpg" -ef archive/2023/keep.jpg ]]
printf 'edited restored photo' > archive/2023/keep.jpg
[[ $(cat "$first/keep.jpg") == 'original photo' ]]
[[ $(completed_snapshots 2023 | wc -l) == 2 ]]
jq -e '.finished == false' "$(workflow_file 2023)" >/dev/null
''')
        self.assertIn("Restore complete", result.stdout)

    def test_restore_with_snapshot_storage_on_a_symlink(self):
        self.bash('''
mkdir checkpoint-storage
ln -s "$PWD/checkpoint-storage" "$SNAPSHOTS_ROOT"
remember_year 2023 "$PWD/archive/2023"
first=$(take_snapshot 2023 "$PWD/archive/2023")
rm archive/2023/keep.jpg
cmd_restore 2023 --yes -- keep.jpg
[[ $(cat archive/2023/keep.jpg) == 'original photo' ]]
[[ ! "$first/keep.jpg" -ef archive/2023/keep.jpg ]]
''')

    def test_restore_preview_and_overwrite_protection(self):
        self.bash('''
remember_year 2023 "$PWD/archive/2023"
first=$(take_snapshot 2023 "$PWD/archive/2023")
printf 'new contents' > archive/2023/keep.jpg
if cmd_restore 2023 --yes -- keep.jpg; then exit 90; fi
[[ $(cat archive/2023/keep.jpg) == 'new contents' ]]
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
if cmd_restore 2023 --overwrite -- keep.jpg; then exit 91; fi
[[ $(cat archive/2023/keep.jpg) == 'new contents' ]]
cmd_restore 2023 --overwrite --yes -- keep.jpg
[[ $(cat archive/2023/keep.jpg) == 'original photo' ]]
latest=$(latest_snapshot 2023)
[[ $(cat "$latest/keep.jpg") == 'new contents' ]]
''')

    def test_restore_running_or_unknown_stack_is_refused(self):
        self.bash(self.prepare_stack() + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
rm archive/2023/keep.jpg
if cmd_restore 2023 --yes -- keep.jpg; then exit 90; fi
compose() { return 1; }
if cmd_restore 2023 --yes -- keep.jpg; then exit 91; fi
[[ ! -e archive/2023/keep.jpg ]]
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
''')

    def test_restore_rejects_paths_and_symlinks(self):
        self.bash('''
remember_year 2023 "$PWD/archive/2023"
mkdir -p archive/2023/nested outside
printf nested > archive/2023/nested/photo.jpg
first=$(take_snapshot 2023 "$PWD/archive/2023")
ln -s "$PWD/outside" archive/2023/escape
ln -s "$first/keep.jpg" "$first/link.jpg"
ln -s "$PWD/outside" "$first/source-escape"
for relative in /tmp/photo ../photo nested/../keep.jpg ./keep.jpg escape/photo.jpg link.jpg source-escape/photo.jpg; do
  if cmd_restore 2023 --yes --overwrite -- "$relative"; then exit 90; fi
done
rm archive/2023/keep.jpg
ln -s "$PWD/outside/target" archive/2023/keep.jpg
if cmd_restore 2023 --yes --overwrite -- keep.jpg; then exit 91; fi
[[ ! -e outside/target && ! -e outside/photo.jpg ]]
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
''')

    def test_restore_preserves_nested_special_names(self):
        name = "nested\n/line\nbreak $'\" \\#012.jpg\n"
        file = self.live / name
        file.parent.mkdir()
        file.write_text("special photo")
        self.bash('''
remember_year 2023 "$PWD/archive/2023"
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
''' + f'rm -- {shlex.quote(str(file))}\ncmd_restore 2023 --yes -- {shlex.quote(name)}')
        self.assertEqual(file.read_text(), "special photo")

    def test_restore_cancellation_does_not_snapshot_or_write(self):
        result = self.bash('''
remember_year 2023 "$PWD/archive/2023"
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
rm archive/2023/keep.jpg
is_interactive() { return 0; }
confirm() { return 1; }
cmd_restore 2023 -- keep.jpg
[[ ! -e archive/2023/keep.jpg ]]
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
''')
        self.assertIn("Restore cancelled", result.stdout)

    def test_restore_checkpoint_or_copy_failure_cannot_report_success(self):
        for failure in ("checkpoint", "copy"):
            with self.subTest(failure=failure):
                hook = "take_snapshot() { return 23; }" if failure == "checkpoint" else "cp() { return 23; }"
                result = self.bash('''
remember_year 2023 "$PWD/archive/2023"
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
rm -f archive/2023/keep.jpg
''' + hook + '\ncmd_restore 2023 --yes -- keep.jpg', success=False)
                self.assertNotIn("Restore complete", result.stdout)
                self.assertFalse((self.live / "keep.jpg").exists())
                self.assertEqual(list(self.live.glob(".photo-triage-restore.*")), [])
                (self.live / "keep.jpg").write_text("original photo")

    def test_interrupted_restore_cleans_temporary_copy(self):
        script = self.prefix + '''
remember_year 2023 "$PWD/archive/2023"
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
rm archive/2023/keep.jpg
cp() { sleep 30 & local child=$!; touch "$PWD/copy-ready"; wait "$child"; }
cmd_restore 2023 --yes -- keep.jpg
'''
        process = subprocess.Popen(
            ["bash", "-c", script], cwd=self.root, start_new_session=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.monotonic() + 5
            while not (self.root / "copy-ready").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue((self.root / "copy-ready").exists())
            os.killpg(process.pid, signal.SIGTERM)
            process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
        self.assertFalse((self.live / "keep.jpg").exists())
        self.assertEqual(list(self.live.glob(".photo-triage-restore.*")), [])
        self.assertEqual(len(list((self.tool / "snapshots" / "2023").glob("[0-9]*"))), 2)

    def test_finish_default_keeps_stack_cleanup_retains_recovery(self):
        result = self.bash(self.prepare_stack() + '''
first=$(take_snapshot 2023 "$PWD/archive/2023")
cmd_finish 2023 --yes
[[ -f "$STACKS_DIR/2023/.env" ]]
jq -e '.finished == true' "$(workflow_file 2023)" >/dev/null
cmd_finish 2023 --yes --cleanup
[[ ! -e "$STACKS_DIR/2023" ]]
[[ -f "$first/keep.jpg" && -f archive/2023/keep.jpg ]]
[[ $(resolve_photo_path 2023) == "$PWD/archive/2023" ]]
cmd_review 2023
rm archive/2023/keep.jpg
cmd_restore 2023 --yes -- keep.jpg
''')
        self.assertIn("is finished", result.stdout)
        self.assertIn("Restore complete", result.stdout)

    def test_finish_cancellation_and_noninteractive_guard(self):
        self.bash(self.prepare_stack() + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
if cmd_finish 2023; then exit 90; fi
is_interactive() { return 0; }
confirm() { return 1; }
cmd_finish 2023
jq -e '.finished == false' "$(workflow_file 2023)" >/dev/null
[[ -f "$STACKS_DIR/2023/.env" ]]
''')

    def test_finish_failures_abort_completion_and_cleanup(self):
        for failure in ("stop", "review", "restore", "cleanup"):
            with self.subTest(failure=failure):
                hook = {
                    "stop": "cmd_review() { echo unexpected-review; }; compose() { return 9; }",
                    "review": "cmd_review() { return 9; }",
                    "restore": "is_interactive() { return 0; }; confirm() { return 0; }; cmd_restore() { return 9; }",
                    "cleanup": "cmd_destroy() { return 9; }",
                }[failure]
                flags = "" if failure == "restore" else "--yes --cleanup"
                result = self.bash(self.prepare_stack() + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
''' + hook + f'\nif cmd_finish 2023 {flags}; then exit 90; fi\n' + '''
jq -e '.finished == false' "$(workflow_file 2023)" >/dev/null
[[ -f "$STACKS_DIR/2023/.env" ]]
''')
                self.assertNotIn("is finished", result.stdout)
                self.assertNotIn("unexpected-review", result.stdout)

    def test_start_reopens_finished_year_after_cleanup(self):
        result = self.bash(self.prepare_stack() + '''
first=$(take_snapshot 2023 "$PWD/archive/2023")
cmd_finish 2023 --yes --cleanup
cmd_start 2023
[[ $(first_snapshot 2023) == "$first" ]]
jq -e '.finished == false' "$(workflow_file 2023)" >/dev/null
[[ -f "$STACKS_DIR/2023/.env" ]]
''')
        self.assertIn("Server ready", result.stdout)

    def test_import_status_reports_counts_and_unsupported_responses(self):
        result = self.bash('''
login_token() { echo token; }; find_library() { echo library; }
curl() { case "$*" in *queues/library*) echo '{"name":"library","isPaused":false,"statistics":{"active":2,"waiting":3,"delayed":1,"paused":0,"failed":0}}' ;; *) echo '{"photos":42,"videos":3}' ;; esac; }
show_import_status http://fixture 2023
curl() { echo '{}'; }
show_import_status http://fixture 2023
''')
        self.assertIn("2 running, 4 queued", result.stdout)
        self.assertIn("Photos available: 42", result.stdout)
        self.assertIn("Import status unavailable", result.stdout)
        self.assertNotIn("complete", result.stdout.lower())

    def test_mutating_commands_use_exclusive_year_lock(self):
        self.bash('''
mkdir -p "$SNAPSHOTS_ROOT/2023"
exec {fd}>"$SNAPSHOTS_ROOT/2023/.workflow.lock"
flock -x "$fd"
if with_year_lock 2023 touch "$PWD/should-not-exist"; then exit 90; fi
[[ ! -e "$PWD/should-not-exist" ]]
''')

    def test_actual_executable_opens_guide_in_a_terminal(self):
        shutil.copy(fixtures.PROJECT / "photo-triage.sh", self.tool)
        shutil.copytree(fixtures.PROJECT / "lib", self.tool / "lib")
        master, slave = pty.openpty()
        env = os.environ.copy()
        env.pop("ARCHIVE_ROOT", None)
        process = subprocess.Popen(
            [str(self.tool / "photo-triage.sh")], cwd=self.root,
            stdin=slave, stdout=slave, stderr=slave, env=env,
        )
        os.close(slave)
        output = bytearray()
        try:
            os.write(master, f"1\n{self.root / 'archive'}\n0\n0\n".encode())
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    try:
                        block = os.read(master, 8192)
                    except OSError:
                        break
                    if not block:
                        break
                    output.extend(block)
                elif process.poll() is not None:
                    break
            self.assertEqual(process.wait(timeout=2), 0, output.decode())
        finally:
            os.close(master)
            if process.poll() is None:
                process.kill()
                process.wait()
        self.assertIn("Choose a year:", output.decode())
        self.assertIn("2023", output.decode())
        self.assertTrue((self.tool / ".photo-triage.json").exists())

    def test_unknown_compose_shape_cannot_authorize_restore(self):
        result = self.bash(self.prepare_stack() + '''
compose() { echo '{}'; }
[[ $(stack_activity 2023) == unavailable ]]
assert_paused 2023
''', success=False)
        self.assertIn("Cannot verify", result.stderr)

    def test_guide_lists_retained_years_when_root_is_offline(self):
        script = self.prefix + '''
is_interactive() { return 0; }
remember_root "$PWD/archive"
remember_year 2023 "$PWD/archive/2023"
mv archive offline
cmd_guide
'''
        result = subprocess.run(
            ["bash", "-c", script], cwd=self.root, input="1\n0\n0\n",
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("2023 — Unavailable", result.stdout)
        self.assertIn("Showing retained years", result.stderr)

    def test_port_owner_must_be_the_years_server(self):
        self.bash(self.prepare_stack() + '''
if stack_owns_port 2023; then exit 90; fi
jq 'map(if .Service == "immich-server" then .Publishers=[{PublishedPort:2023,TargetPort:2283,Protocol:"tcp"}] else . end)' "$PWD/containers.json" > "$PWD/with-ports.json"
mv "$PWD/with-ports.json" "$PWD/containers.json"
stack_owns_port 2023
''')

    def test_scan_command_only_queues_scan(self):
        self.bash(self.prepare_stack() + '''
login_token() { echo token; }
find_library() { echo library; }
trigger_scan() { echo scan >> "$PWD/events"; }
cmd_rescan 2023
[[ ! -f "$STACKS_DIR/2023/.configured" ]]
[[ -z $(latest_snapshot 2023) ]]
''')
        events = (self.root / "events").read_text()
        self.assertIn("scan", events)
        self.assertNotIn("configure", events)

    def test_start_accepts_postgres_owned_directory_without_writing_it(self):
        self.bash(self.prepare_stack() + '''
touch "$STACKS_DIR/2023/.configured"
mkdir -p "$STACKS_DIR/2023/pgdata"
chmod 000 "$STACKS_DIR/2023/pgdata"
trap 'chmod 700 "$STACKS_DIR/2023/pgdata"' EXIT
cmd_start 2023
[[ -z $(latest_snapshot 2023) ]]
''')

    def test_database_ownership_recovery_is_scoped_and_removes_helper_network(self):
        if os.geteuid() == 0:
            self.skipTest("Host root can access mode-000 directories without ownership recovery")
        self.bash(self.prepare_stack() + '''
mkdir -p "$STACKS_DIR/2023/pgdata"
chmod 000 "$STACKS_DIR/2023/pgdata"
trap 'chmod 700 "$STACKS_DIR/2023/pgdata"' EXIT
compose() {
  shift
  case "$1" in
    config) jq -cn --arg path "$STACKS_DIR/2023/pgdata" '{services:{database:{volumes:[{type:"bind",target:"/var/lib/postgresql/data",source:$path}]}}}' ;;
    run) printf '%s\\n' "$*" >> "$PWD/events"; chmod 700 "$STACKS_DIR/2023/pgdata" ;;
    down) echo helper-down >> "$PWD/events" ;;
  esac
}
reclaim_database_directory 2023
grep -q -- '--no-deps --user 0 --entrypoint /bin/sh database' "$PWD/events"
grep -q helper-down "$PWD/events"
''')

    def test_cleanup_refuses_archive_inside_stack_storage(self):
        self.bash(self.prepare_stack() + '''
mkdir -p "$STACKS_DIR/2023/photos"
stack_photo_path() { printf '%s\\n' "$STACKS_DIR/2023/photos"; }
rm "$(workflow_file 2023)"
if cmd_destroy 2023 --yes; then exit 90; fi
[[ -d "$STACKS_DIR/2023/photos" ]]
''')

    def test_cleanup_refuses_storage_overlap_through_a_symlink(self):
        result = self.bash(self.prepare_stack() + '''
mkdir -p "$STACKS_DIR/2023/photos"
printf original > "$STACKS_DIR/2023/photos/precious.jpg"
ln -s "$STACKS_DIR/2023/photos" archive-alias
stack_photo_path() { printf '%s\\n' "$PWD/archive-alias"; }
rm "$(workflow_file 2023)"
if cmd_destroy 2023 --yes; then exit 90; fi
[[ -f "$STACKS_DIR/2023/photos/precious.jpg" ]]
[[ ! -f "$PWD/events" ]]
''')
        self.assertIn("overlaps", result.stderr)

    def test_restore_refuses_symlink_ancestor_of_archive(self):
        self.bash('''
remember_year 2023 "$PWD/archive/2023"
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
mv archive relocated
ln -s relocated archive
if cmd_restore 2023 --yes --overwrite -- keep.jpg; then exit 90; fi
[[ $(cat relocated/2023/keep.jpg) == 'original photo' ]]
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
''')


if __name__ == "__main__":
    unittest.main()
