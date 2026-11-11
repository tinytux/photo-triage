"""Deployment configuration must preserve local defaults and private credentials."""

import json
import shutil
import subprocess
import unittest

import test_regressions as fixtures


class LanTests(unittest.TestCase):
    setUp = fixtures.RegressionTests.setUp
    bash = fixtures.RegressionTests.bash
    require_compose = fixtures.RegressionTests.require_compose

    def test_private_settings_are_loaded_without_printing_the_password(self):
        shutil.copy(fixtures.PROJECT / "photo-triage.sh", self.tool)
        shutil.copytree(fixtures.PROJECT / "lib", self.tool / "lib")
        (self.tool / ".photo-triage.conf").write_text(
            "PHOTO_TRIAGE_ADMIN_EMAIL=review@example.test\n"
            "PHOTO_TRIAGE_ADMIN_PASSWORD='private-test-password'\n"
            "PHOTO_TRIAGE_WEB_HOST=192.0.2.10\n"
        )
        result = subprocess.run(
            ["bash", str(self.tool / "photo-triage.sh"), "--help"],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("http://192.0.2.10:<year>", result.stdout)
        self.assertIn("review@example.test", result.stdout)
        self.assertNotIn("private-test-password", result.stdout + result.stderr)

    def test_lan_with_default_password_fails_before_storage_or_docker(self):
        result = self.bash('''
PHOTO_TRIAGE_BIND_ADDRESS=0.0.0.0
ADMIN_PASSWORD=admin
require_docker() { touch unexpected-docker; }
if preflight_start 2023 "$PWD/archive/2023"; then exit 99; fi
[[ ! -e unexpected-docker ]]
''')
        self.assertIn("LAN access requires", result.stderr)

    def test_compose_defaults_to_loopback_and_can_explicitly_publish_to_lan(self):
        self.require_compose()
        result = self.bash('''
ensure_env_file 2023 "$PWD/archive" >/dev/null
compose 2023 config --format json
PHOTO_TRIAGE_BIND_ADDRESS=0.0.0.0
compose 2023 config --format json
''')
        decoder = json.JSONDecoder()
        local, consumed = decoder.raw_decode(result.stdout)
        lan = json.loads(result.stdout[consumed:])
        self.assertEqual(local["services"]["immich-server"]["ports"][0]["host_ip"], "127.0.0.1")
        self.assertEqual(lan["services"]["immich-server"]["ports"][0]["host_ip"], "0.0.0.0")

    def test_login_and_signup_encode_special_characters_in_credentials(self):
        result = self.bash('''
ADMIN_EMAIL='review@example.test'
ADMIN_PASSWORD='quoted"password\\with$symbols'
ADMIN_NAME='Review "Admin"'
curl() {
  while [[ $# -gt 0 ]]; do
    if [[ "$1" == -d ]]; then printf '%s\\n' "$2" >> "$PWD/payloads"; shift; fi
    shift
  done
  printf '{"accessToken":"test-token"}\\n'
}
get_access_token http://localhost:2023 >/dev/null
cat payloads
''')
        signup, login = map(json.loads, result.stdout.splitlines())
        self.assertEqual(signup["name"], 'Review "Admin"')
        for payload in (signup, login):
            self.assertEqual(payload["password"], 'quoted"password\\with$symbols')

    def test_open_uses_advertised_lan_host(self):
        result = self.bash('''
PHOTO_TRIAGE_WEB_HOST=192.0.2.10
stack_activity() { echo active; }
open_browser() { printf '%s\\n' "$1"; }
cmd_open 2026
''')
        self.assertEqual(result.stdout.strip(), "http://192.0.2.10:2026")
