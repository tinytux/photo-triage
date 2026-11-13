"""Python year lifecycle with fake Docker/Immich and disposable data."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from runtime import YearRuntime
from source_sync import SyncError, read_json


class FakeStack:
    def __init__(self, root, year, **kwargs):
        self.directory = root / 'stacks' / year
        self.directory.mkdir(parents=True)
        self.env_file = self.directory / '.env'
        self.env_file.touch()
        self.running = True
    def activity(self): return 'active' if self.running else 'inactive'
    def stop(self): self.running = False
    def start(self): self.running = True
    def photo_path(self): return self.path


class FakeAPI:
    def __init__(self, *args, **kwargs): self.token = None
    def login(self): self.token = 'token'
    def ensure_safety(self, year): return 'library'
    def synchronize_favorites(self, year, path, export=True): pass
    def wait_for_server(self): pass


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.live = self.root / 'archive/2026'
        self.live.mkdir(parents=True)
        (self.live / 'a.jpg').write_bytes(b'original')
        settings = SimpleNamespace(tool_dir=self.root, bind_address='127.0.0.1', immich_version='v3.3.5',
                                   admin_email='admin@local', admin_password='admin', admin_name='Admin',
                                   favorite_sync_timeout=1800, web_host='localhost')
        self.runtime = YearRuntime(settings, '2026', stack_factory=FakeStack, api_factory=FakeAPI)
        self.runtime.stack.path = self.live
        self.runtime.remember(self.live, False)

    def test_finish_preserves_trash_and_marks_finished_after_stopping(self):
        plan = {'version': 1, 'photoPath': str(self.live), 'libraryId': 'library', 'complete': False,
                'entries': [{'source': 'a.jpg', 'destination': '.deleted/a.jpg', 'action': 'move', 'done': False}]}
        with patch('runtime.collect_trash', return_value=plan):
            with self.runtime.locked():
                self.runtime.finish(confirmed=True)
        self.assertFalse(self.runtime.stack.running)
        self.assertEqual((self.live / '.deleted/a.jpg').read_bytes(), b'original')
        self.assertTrue(read_json(self.runtime.workflow)['finished'])

    def test_failed_export_still_stops_stack_and_does_not_mark_finished(self):
        with patch.object(self.runtime.api, 'synchronize_favorites', side_effect=SyncError('failed')):
            with self.assertRaises(SyncError):
                self.runtime.finish(confirmed=True)
        self.assertFalse(self.runtime.stack.running)
        self.assertFalse(read_json(self.runtime.workflow)['finished'])
        self.assertTrue((self.live / 'a.jpg').exists())

    def test_saved_path_cannot_be_reassigned(self):
        other = self.root / 'other'
        other.mkdir()
        with self.assertRaises(SyncError):
            self.runtime.remember(other)

    def test_port_check_ignores_closed_connections_but_detects_listeners(self):
        time_wait = 'header\n0: 0100007F:07EA 0100007F:1234 06\n'
        listen = 'header\n0: 0100007F:07EA 00000000:0000 0A\n'
        with patch.object(Path, 'read_text', return_value=time_wait):
            self.assertFalse(self.runtime._port_in_use())
        with patch.object(Path, 'read_text', return_value=listen):
            self.assertTrue(self.runtime._port_in_use())


if __name__ == '__main__':
    unittest.main()
