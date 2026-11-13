"""Remote restart guard tests use a fake stack and clock."""
from pathlib import Path
import fcntl
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from source_sync import SyncError, atomic_json, read_json
from sync_guard import SyncGuard
import sync_guard_service


class FakeClock:
    def __init__(self): self.value = 0
    def now(self): return self.value
    def sleep(self, seconds): self.value += seconds


class FakeStack:
    def __init__(self, directory): self.running, self.directory, self.scans = True, directory, 0
    def activity(self): return 'active' if self.running else 'inactive'
    def stop(self): self.running = False
    def start(self): self.running = True
    def scan(self, api): self.scans += 1


class FakeAPI:
    def login(self): pass
    def ensure_safety(self, year): pass
    def synchronize_favorites(self, year, path): pass
    def wait_for_server(self): pass
    def library(self, year): return {'id': 'library'}
    def assets(self, library): return []


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.clock = FakeClock()
        self.stack = FakeStack(self.root)
        self.runtime = SimpleNamespace(year='2026', stack=self.stack, api=FakeAPI(),
                                       snapshots=self.root / 'snapshots', photo_path=lambda: self.root,
                                       _already_preserved=lambda path: False)
        self.guard = SyncGuard(self.runtime, self.root / 'job', 'a' * 32, lease_seconds=3,
                               clock=self.clock.now, sleep=self.clock.sleep)

    def test_disconnect_times_out_and_restarts_remote_stack(self):
        with patch('sync_guard.collect_trash', return_value={'entries': []}):
            self.assertFalse(self.guard.run())
        self.assertTrue(self.stack.running)
        self.assertEqual(self.stack.scans, 0)
        self.assertEqual(read_json(self.guard.state_file)['phase'], 'interrupted')

    def test_completed_sync_restarts_and_requests_scan(self):
        atomic_json(self.guard.release_file, {'transaction': 'a' * 32, 'result': 'committed'})
        with patch('sync_guard.collect_trash', return_value={'entries': []}):
            self.assertTrue(self.guard.run())
        self.assertTrue(self.stack.running)
        self.assertEqual(self.stack.scans, 1)
        self.assertEqual(read_json(self.guard.state_file)['phase'], 'running')

    def test_abnormal_termination_recovery_restarts_stack(self):
        atomic_json(self.guard.state_file, {'version': 1, 'year': '2026', 'transaction': 'a' * 32, 'phase': 'paused'})
        self.stack.running = False
        self.guard.recover()
        self.assertTrue(self.stack.running)
        self.assertEqual(read_json(self.guard.state_file)['phase'], 'interrupted')

    def test_recovery_waits_for_worker_file_lock_before_restarting(self):
        atomic_json(self.guard.state_file, {'version': 1, 'year': '2026', 'transaction': 'a' * 32, 'phase': 'paused'})
        self.stack.running = False
        directory = self.runtime.snapshots / '2026'
        directory.mkdir(parents=True)
        with (directory / '.workflow.lock').open('a') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            thread = threading.Thread(target=self.guard.recover)
            thread.start()
            time.sleep(0.05)
            self.assertFalse(self.stack.running)
            fcntl.flock(stream, fcntl.LOCK_UN)
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(self.stack.running)

    def test_invalid_release_restarts_stack_and_fails_closed(self):
        atomic_json(self.guard.release_file, {'transaction': 'b' * 32, 'result': 'committed'})
        with patch('sync_guard.collect_trash', return_value={'entries': []}):
            with self.assertRaises(SyncError): self.guard.run()
        self.assertTrue(self.stack.running)
        self.assertEqual(read_json(self.guard.state_file)['phase'], 'interrupted')

    def test_concurrent_review_change_leaves_stack_running_and_reports_conflict(self):
        atomic_json(self.guard.release_file, {'transaction': 'a' * 32, 'result': 'committed'})
        before = {'id': 'a', 'originalPath': '/import/2026/a.jpg',
                  'isFavorite': False, 'isTrashed': False, 'updatedAt': 'one'}
        after = dict(before, isFavorite=True, updatedAt='two')
        with patch('sync_guard.collect_trash', return_value={'entries': []}), \
             patch.object(self.runtime.api, 'assets', side_effect=[[before], [before], [after]]):
            with self.assertRaisesRegex(SyncError, 'changed during sync'):
                self.guard.run()
        self.assertTrue(self.stack.running)
        self.assertEqual(self.stack.scans, 0)
        self.assertEqual(read_json(self.guard.state_file)['phase'], 'conflict')

    def test_detached_service_has_abnormal_exit_recovery(self):
        proxmox = MagicMock()
        sync_guard_service.launch(proxmox, Path('/opt/photo-triage'), 'photo-triage', '2026', 'a' * 32)
        args = proxmox.container.call_args.args
        self.assertEqual(args[0], 'systemd-run')
        self.assertIn('User=photo-triage', args)
        self.assertIn('TimeoutStopSec=infinity', args)
        self.assertTrue(any(value.startswith('ExecStopPost=') and value.endswith(' recover') for value in args))
        self.assertIn('run', args)

    def test_controller_writes_heartbeat_and_release_as_data(self):
        args = ['--tool', str(self.root), '--year', '2026', '--transaction', 'a' * 32, '--location', 'remote']
        sync_guard_service.main(args + ['heartbeat', '--sequence', '5'])
        directory = sync_guard_service.control_directory(self.root, '2026', 'a' * 32)
        self.assertEqual(read_json(directory / 'heartbeat.json')['sequence'], 5)
        sync_guard_service.main(args + ['commit'])
        self.assertEqual(read_json(directory / 'release.json')['result'], 'committed')


if __name__ == '__main__':
    unittest.main()
