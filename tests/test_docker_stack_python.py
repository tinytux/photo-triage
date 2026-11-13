"""Docker Compose configuration tests need no Docker daemon."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from docker_stack import DockerStack, dotenv_path
from source_sync import SyncError

PROJECT = Path(__file__).resolve().parents[1]


class StackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tool = self.root / 'tool'
        self.tool.mkdir()
        shutil.copy(PROJECT / 'docker-compose.yml', self.tool)
        self.photos = self.root / 'photosé$UNSET # "quotes" \\path' / '2026'
        self.photos.mkdir(parents=True)
        self.stack = DockerStack(self.tool, '2026')

    def test_compose_resolves_quoted_photo_paths(self):
        if not shutil.which('docker'):
            self.skipTest('Docker Compose CLI unavailable')
        self.stack.create_environment(self.photos)
        self.assertEqual(self.stack.photo_path(), self.photos)
        data = json.loads(self.stack.compose('config', '--format', 'json', capture=True))
        self.assertEqual(data['services']['immich-server']['ports'][0]['host_ip'], '127.0.0.1')

    def test_environment_is_not_overwritten(self):
        self.stack.create_environment(self.photos)
        self.stack.env_file.write_text('existing')
        self.stack.create_environment(self.photos)
        self.assertEqual(self.stack.env_file.read_text(), 'existing')

    def test_unsafe_year_and_control_characters_are_rejected(self):
        with self.assertRaises(SyncError): DockerStack(self.tool, '../x')
        with self.assertRaises(SyncError): dotenv_path(Path('/tmp/new\nline'))
        with self.assertRaises(SyncError):
            DockerStack(self.tool, '2027', version='ok\nPHOTO_PATH=/').create_environment(self.photos)

    def test_unknown_compose_state_fails_closed(self):
        self.stack.create_environment(self.photos)
        with patch.object(self.stack, 'compose', return_value='{}'):
            self.assertEqual(self.stack.activity(), 'unavailable')
        with patch.object(self.stack, 'compose', return_value='[{"Service":"redis","State":"running"}]'):
            self.assertEqual(self.stack.activity(), 'active')
            self.assertFalse(self.stack.healthy())

    def test_compose_commands_do_not_pollute_worker_protocol_stdout(self):
        with patch('docker_stack.subprocess.run') as run:
            self.stack.compose('up', '-d')
        self.assertEqual(run.call_args.kwargs['stdout'], subprocess.DEVNULL)


if __name__ == '__main__':
    unittest.main()
