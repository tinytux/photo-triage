"""Run with python3 -m unittest discover -s tests -v. No containers are started."""

import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


PROJECT = Path(__file__).resolve().parents[1]


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="photo-tirage-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tool = self.root / "tool $literal's \\path:space"
        self.tool.mkdir()
        shutil.copy(PROJECT / "docker-compose.yml", self.tool)
        self.live = self.root / "archive" / "2023"
        self.live.mkdir(parents=True)
        (self.live / "keep.jpg").write_text("original photo")
        self.prefix = f"""
source {shlex.quote(str(PROJECT / 'photo-tirage.sh'))}
TOOL_DIR={shlex.quote(str(self.tool))}
STACKS_DIR="$TOOL_DIR/stacks"
SNAPSHOTS_ROOT="$TOOL_DIR/snapshots"
COMPOSE_FILE="$TOOL_DIR/docker-compose.yml"
date() {{ printf '20261030-120000\\n'; }}
"""

    def bash(self, script, *, success=True):
        result = subprocess.run(
            ["bash", "-c", self.prefix + script],
            cwd=self.root, capture_output=True, text=True,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_same_second_preserves_existing_checkpoint(self):
        result = self.bash('''
first=$(take_snapshot 2023 "$PWD/archive/2023")
rm archive/2023/keep.jpg
second=$(take_snapshot 2023 "$PWD/archive/2023")
[[ "$first" != "$second" && -f "$first/keep.jpg" && ! -e "$second/keep.jpg" ]]
[[ $(latest_snapshot 2023) == "$second" ]]
printf '%s\\n' "$first" "$second"
''')
        self.assertEqual(len(result.stdout.splitlines()), 2)

    def test_checkpoint_preserves_edits_with_same_size_and_timestamp(self):
        self.bash('''
printf unchanged > archive/2023/unchanged.jpg
first=$(take_snapshot 2023 "$PWD/archive/2023")
printf 'different shot' > archive/2023/keep.jpg
touch -r "$first/keep.jpg" archive/2023/keep.jpg
second=$(take_snapshot 2023 "$PWD/archive/2023")
[[ $(cat "$first/keep.jpg") == 'original photo' ]]
[[ $(cat "$second/keep.jpg") == 'different shot' ]]
[[ ! "$first/keep.jpg" -ef "$second/keep.jpg" ]]
[[ ! archive/2023/keep.jpg -ef "$second/keep.jpg" ]]
[[ "$first/unchanged.jpg" -ef "$second/unchanged.jpg" ]]
''')

    def test_snapshot_refuses_storage_overlap_through_a_symlink(self):
        result = self.bash('''
mkdir -p "$STACKS_DIR/2023/photos"
ln -s "$STACKS_DIR/2023/photos" archive-alias
if take_snapshot 2023 "$PWD/archive-alias"; then exit 99; fi
[[ -z $(latest_snapshot 2023) ]]
''')
        self.assertIn("overlaps", result.stderr)

    def test_filesystem_root_cannot_be_an_archive_or_snapshot_root(self):
        self.bash('''
if archive_outside_storage 2023 /; then exit 99; fi
SNAPSHOTS_ROOT=/
if archive_outside_storage 2023 "$PWD/archive/2023"; then exit 99; fi
''')

    def test_diff_detects_edits_with_same_size_and_timestamp(self):
        result = self.bash('''
first=$(take_snapshot 2023 "$PWD/archive/2023")
printf 'different shot' > archive/2023/keep.jpg
touch -r "$first/keep.jpg" archive/2023/keep.jpg
diff_against_snapshot 2023 "$PWD/archive/2023"
''')
        self.assertIn("keep.jpg", result.stdout)

    def test_concurrent_snapshots_are_serialized_and_unique(self):
        script = self.prefix + '''
rsync() {
  mkdir "$TOOL_DIR/rsync-active" || return 99
  sleep 0.1
  command rsync "$@" || return
  rmdir "$TOOL_DIR/rsync-active"
}
take_snapshot 2023 "$PWD/archive/2023"
'''
        processes = [subprocess.Popen(
            ["bash", "-c", script], cwd=self.root,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for _ in range(3)]
        paths = []
        for process in processes:
            out, err = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, out + err)
            paths.append(out.strip())
        self.assertEqual(len(set(paths)), 3)
        for path in paths:
            self.assertEqual((Path(path) / "keep.jpg").read_text(), "original photo")

    def test_failed_snapshot_is_not_published_even_in_conditional(self):
        self.bash('''
first=$(take_snapshot 2023 "$PWD/archive/2023")
rsync() { touch "${!#}/partial.jpg"; return 23; }
if take_snapshot 2023 "$PWD/archive/2023"; then exit 99; fi
[[ $(latest_snapshot 2023) == "$first" ]]
[[ $(completed_snapshots 2023 | wc -l) == 1 ]]
[[ -z $(find "$SNAPSHOTS_ROOT" -name '.pending-*') ]]
''')

    def test_missing_source_fails_without_publishing(self):
        self.bash('take_snapshot 2023 "$PWD/missing"', success=False)
        result = self.bash('latest_snapshot 2023')
        self.assertEqual(result.stdout, "")

    def test_incomplete_directories_are_hidden_from_baseline_and_listing(self):
        self.bash('''
mkdir -p "$SNAPSHOTS_ROOT/2023/.pending-20200101-000000.abandoned"
printf 'partial' > "$SNAPSHOTS_ROOT/2023/.pending-20200101-000000.abandoned/partial.jpg"
[[ -z $(latest_snapshot 2023) && -z $(first_snapshot 2023) ]]
[[ $(list_snapshots 2023) == 'No snapshots for 2023 yet.' ]]
if diff_against_snapshot 2023 "$PWD/archive/2023" --baseline; then exit 99; fi
first=$(take_snapshot 2023 "$PWD/archive/2023")
[[ $(first_snapshot 2023) == "$first" ]]
[[ $(list_snapshots 2023) != *pending* ]]
''')

    def test_interrupted_snapshot_is_not_published(self):
        ready = self.root / "ready"
        script = self.prefix + '''
rsync() { sleep 30 & local child=$!; touch "$PWD/ready"; wait "$child"; }
take_snapshot 2023 "$PWD/archive/2023"
'''
        process = subprocess.Popen(
            ["bash", "-c", script], cwd=self.root, start_new_session=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), "Snapshot did not begin")
            os.killpg(process.pid, signal.SIGTERM)
            process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
        self.assertEqual(self.bash('latest_snapshot 2023').stdout, "")

    def test_baseline_covers_previous_sessions_and_legacy_names(self):
        result = self.bash('''
first=$(take_snapshot 2023 "$PWD/archive/2023")
rm archive/2023/keep.jpg
second=$(take_snapshot 2023 "$PWD/archive/2023")
[[ $(diff_against_snapshot 2023 "$PWD/archive/2023") != *keep.jpg* ]]
baseline=$(diff_against_snapshot 2023 "$PWD/archive/2023" --baseline)
[[ "$baseline" == *keep.jpg* && "$baseline" == *"$first"* ]]
named=$(diff_against_snapshot 2023 "$PWD/archive/2023" "${first##*/}")
[[ "$named" == "$baseline" ]]
printf '%s\\n' "$baseline"
''')
        self.assertIn("keep.jpg", result.stdout)

    def require_compose(self):
        if shutil.which("docker") is None or subprocess.run(
            ["docker", "compose", "version"], capture_output=True,
        ).returncode:
            self.skipTest("Docker Compose CLI is required (no daemon needed)")

    def test_relative_and_special_paths_match_compose_mount(self):
        self.require_compose()
        special_root = self.root / 'photos$UNSET_REVIEW_VAR # \'single "double \\path:colon'
        special_live = special_root / "2023"
        special_live.mkdir(parents=True)
        (special_live / "keep.jpg").write_text("special photo")
        result = self.bash(f'''
ensure_env_file 2023 {shlex.quote('./' + special_root.name)} >/dev/null
actual=$(stack_photo_path 2023)
[[ "$actual" == {shlex.quote(str(special_live))} ]]
snapshot=$(cmd_snapshot 2023)
[[ -f "$snapshot/keep.jpg" ]]
compose 2023 config --format json
''')
        config = json.loads(result.stdout)
        volumes = config["services"]["immich-server"]["volumes"]
        sources = {v["target"]: v["source"].replace("$$", "$") for v in volumes}
        self.assertEqual(sources["/import/2023"], str(special_live))
        self.assertEqual(sources["/data"], str(self.tool / "stacks/2023/upload"))
        database = config["services"]["database"]["volumes"][0]["source"].replace("$$", "$")
        self.assertEqual(database, str(self.tool / "stacks/2023/pgdata"))

    def test_legacy_relative_path_uses_compose_directory(self):
        self.require_compose()
        self.bash('''
ensure_env_file 2023 ./archive >/dev/null
sed -i 's|^PHOTO_PATH=.*|PHOTO_PATH=../archive/2023|' "$STACKS_DIR/2023/.env"
[[ $(stack_photo_path 2023) == "$PWD/archive/2023" ]]
snapshot=$(cmd_snapshot 2023)
[[ -f "$snapshot/keep.jpg" ]]
''')

    def test_api_failures_propagate_without_triggering_scan(self):
        mock = '''
curl() {
  local request="$*"
  printf '%s\\n' "$request" >> "$PWD/requests"
  case "$request" in
    *admin-sign-up*) return 22 ;;
    *auth/login*)
      [[ "$MODE" != login-http ]] || return 22
      if [[ "$MODE" == login-null ]]; then echo '{"accessToken":null}'; else echo '{"accessToken":"token"}'; fi ;;
    *users/me/preferences*) [[ "$MODE" != preferences-http ]] ;;
    *users/me*)
      if [[ "$MODE" == owner-null ]]; then echo '{"id":null}'; else echo '{"id":"owner"}'; fi ;;
    *admin/config*) echo '{"trash":{"enabled":true,"days":36500}}' ;;
    *'-X PUT'*libraries*) [[ "$MODE" != update-http ]] ;;
    *'/scan'*) [[ "$MODE" != scan-http ]] ;;
    *'-X POST'*libraries*)
      [[ "$MODE" != create-http ]] || return 22
      if [[ "$MODE" == create-null ]]; then echo '{"id":null}'; else echo '{"id":"created"}'; fi ;;
    *libraries*)
      case "$MODE" in
        list-http) return 22 ;;
        list-invalid) echo '{}' ;;
        library-null) echo '[{"id":null,"importPaths":["/import/2023"]}]' ;;
        create-*) echo '[]' ;;
        *) echo '[{"id":"existing","importPaths":["/import/2023"]}]' ;;
      esac ;;
    *) return 99 ;;
  esac
}
'''
        failures = ["login-http", "login-null", "owner-null", "preferences-http",
                    "list-http", "list-invalid", "library-null", "create-http",
                    "create-null", "update-http", "scan-http"]
        for mode in failures + ["success", "create-success"]:
            with self.subTest(mode=mode):
                self.bash(f'MODE={shlex.quote(mode)}\n: > "$PWD/requests"\n' + mock + '''
result=$(configure_immich http://fixture 2023)
''', success=mode not in failures)
                requests = (self.root / "requests").read_text()
                self.assertEqual("/scan" in requests, mode in ["success", "create-success", "scan-http"])
                if mode in ["list-http", "list-invalid", "library-null"]:
                    self.assertNotIn("-X POST http://fixture/api/libraries", requests)


if __name__ == "__main__":
    unittest.main()
