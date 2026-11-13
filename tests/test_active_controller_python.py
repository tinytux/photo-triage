"""Active sync orchestration against fake remote services and disposable files."""
from pathlib import Path
import sys
import tempfile
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'lib'))
from active_controller import ActiveController, LocalGuard
from source_sync import SyncError, describe, read_json
import sync_coordinator
import source_sync
from test_source_sync import FakeClient


class Worker(FakeClient):
    def action(self, function, *args):
        if function == 'stack_activity': return 'active'
        return super().action(function, *args)
    def __exit__(self, *args):
        self.closed = True


class Guard:
    def __init__(self):
        self.actions = []
        self.conflict = False
    def start(self): self.actions.append('start')
    def heartbeat(self, sequence): pass
    def wait(self, phase):
        self.actions.append('wait ' + phase)
        if phase == 'running' and self.conflict: raise SyncError('remote conflict')
    def release(self, committed): self.actions.append('commit' if committed else 'cancel')
    def read(self, name):
        if name == 'trash': return {'entries': [{'source': 'a.jpg', 'action': 'move'}]}
        if name == 'versions': return {'asset': {'isTrashed': True}}
        raise AssertionError(name)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / 'archive/2026'
        self.working = self.root / 'working/2026'
        self.tool = self.root / 'tool'
        for path in (self.archive, self.working, self.tool): path.mkdir(parents=True)
        (self.archive / 'a.jpg').write_bytes(b'old')
        (self.working / 'a.jpg').write_bytes(b'old')
        (self.archive / 'new.jpg').write_bytes(b'new')
        info = describe(self.archive / 'a.jpg')
        bundle = {'path': 'a.jpg', 'media': True, 'files': {'original': info}}
        self.entities = {'id': {'a': bundle, 'w': bundle}}
        self.guard = Guard()
        self.workers = []
        def worker():
            result = Worker({'working_root': str(self.working.parent)}, self.tool, '2026')
            self.workers.append(result)
            return result
        self.controller = ActiveController('2026', self.archive, self.root / 'state',
                                           self.entities, worker, self.guard,
                                           sync_state={'version': 1, 'years': {'2026': {'entities': self.entities}},
                                                       'known': {}, 'assignments': {}, 'sources': {}})

    def test_sync_releases_worker_before_restart_and_preserves_trash(self):
        original_release = self.guard.release
        def release(committed):
            self.assertTrue(self.workers[-1].closed)
            original_release(committed)
        self.guard.release = release
        self.controller.run()
        self.assertEqual(self.guard.actions, ['start', 'wait paused', 'commit', 'wait running'])
        self.assertEqual((self.archive / '.deleted/a.jpg').read_bytes(), b'old')
        self.assertEqual((self.working / 'a.jpg').read_bytes(), b'old')
        self.assertEqual((self.working / 'new.jpg').read_bytes(), b'new')
        self.assertFalse(self.controller.transaction.journal.exists())
        state = read_json(self.root / 'state/state.json')
        old_hash = describe(self.working / 'a.jpg')['sha256']
        self.assertTrue(state['known'][old_hash]['rejected'])
        self.assertFalse(state['years']['2026']['finished'])

    def test_restart_conflict_keeps_applied_transaction_pending(self):
        self.guard.conflict = True
        with self.assertRaisesRegex(SyncError, 'conflict'):
            self.controller.run()
        pending = read_json(self.controller.transaction.journal)
        self.assertEqual(pending['phase'], 'applied')
        self.assertEqual((self.working / 'a.jpg').read_bytes(), b'old')
        self.assertFalse(self.controller.transaction.baseline.exists())

    def test_reconnect_commits_applied_transaction_before_new_restoration(self):
        self.guard.conflict = True
        with self.assertRaisesRegex(SyncError, 'conflict'):
            self.controller.run()
        self.guard.conflict = False
        self.guard.read = lambda name: {'entries': []} if name == 'trash' else {'asset': {'isTrashed': False}}
        self.controller.run()
        self.assertEqual((self.archive / 'a.jpg').read_bytes(), b'old')
        self.assertFalse((self.archive / '.deleted/a.jpg').exists())
        self.assertFalse(self.controller.transaction.journal.exists())

    def test_reconnect_resumes_prepared_transaction_before_new_restoration(self):
        from unittest.mock import patch
        with patch.object(self.controller.transaction, 'resume', side_effect=SyncError('disconnected')):
            with self.assertRaisesRegex(SyncError, 'disconnected'):
                self.controller.run()
        self.assertEqual(read_json(self.controller.transaction.journal)['phase'], 'prepared')
        self.guard.read = lambda name: {'entries': []} if name == 'trash' else {'asset': {'isTrashed': False}}
        self.controller.run()
        self.assertEqual((self.archive / 'a.jpg').read_bytes(), b'old')
        self.assertFalse((self.archive / '.deleted/a.jpg').exists())
        self.assertFalse(self.controller.transaction.journal.exists())

    def test_phone_additions_can_follow_active_sync_without_reviving_trash(self):
        from unittest.mock import patch
        self.controller.run()
        phone = self.root / 'phone'
        phone.mkdir()
        (phone / '20260101_100000.jpg').write_bytes(b'old')
        (phone / '20260102_100000.jpg').write_bytes(b'phone addition')
        config = {'archive_root': str(self.archive.parent), 'working_root': str(self.working.parent),
                  'state_root': str(self.root / 'state'), 'sources': [{'id': 'phone', 'path': str(phone)}]}
        coordinator = sync_coordinator.Coordinator(config, self.tool, Worker)
        real_scan = source_sync.scan_sources
        with patch.object(sync_coordinator, 'scan_sources',
                          lambda *a, **kw: real_scan(*a, metadata_reader=lambda paths: {}, **kw)), \
             patch.object(sync_coordinator, 'say'):
            coordinator.add('2026')
        self.assertEqual((self.working / '20260102_100000.jpg').read_bytes(), b'phone addition')
        self.assertEqual((self.working / 'a.jpg').read_bytes(), b'old')
        self.assertFalse((self.working / '20260101_100000.jpg').exists())
        self.assertEqual((self.archive / '.deleted/a.jpg').read_bytes(), b'old')

    def test_local_guard_launches_detached_and_uses_durable_control_files(self):
        from unittest.mock import patch
        guard = LocalGuard(self.tool, '2026', 'f' * 32)
        with patch('active_controller.subprocess.Popen') as process:
            guard.start()
        self.assertTrue(process.call_args.kwargs['start_new_session'])
        guard.heartbeat(2)
        guard.release(True)
        self.assertEqual(read_json(guard.directory / 'heartbeat.json')['sequence'], 2)
        self.assertEqual(read_json(guard.directory / 'release.json')['result'], 'committed')
        self.assertEqual(guard.read('status'), {'phase': 'starting'})

    def test_local_reconnect_recovers_only_interrupted_guards(self):
        from unittest.mock import patch
        from source_sync import atomic_json
        guard = LocalGuard(self.tool, '2026', 'f' * 32)
        old = guard.directory.parent / ('a' * 32)
        atomic_json(old / 'status.json', {'phase': 'paused'})
        finished = guard.directory.parent / ('b' * 32)
        atomic_json(finished / 'status.json', {'phase': 'running'})
        with patch('active_controller.guard_service_main') as recover:
            guard.recover_interrupted()
        recover.assert_called_once_with(['--tool', str(self.tool), '--year', '2026',
                                         '--transaction', 'a' * 32, '--location', 'local', 'recover'])

    def test_local_reconnect_refuses_to_race_running_guard(self):
        import fcntl
        guard = LocalGuard(self.tool, '2026', 'f' * 32)
        guard.directory.parent.mkdir(parents=True)
        with (guard.directory.parent / '.guard.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(SyncError, 'still running'):
                guard.recover_interrupted()

    def test_finish_after_active_sync_keeps_rejection_state(self):
        self.controller.run()
        (self.working / '.deleted').mkdir(exist_ok=True)
        (self.working / 'a.jpg').rename(self.working / '.deleted/a.jpg')
        config = {'archive_root': str(self.archive.parent), 'working_root': str(self.working.parent),
                  'state_root': str(self.root / 'state'), 'sources': []}
        coordinator = sync_coordinator.Coordinator(config, self.tool, Worker)
        coordinator.synchronize('2026', 'publish')
        state = read_json(self.root / 'state/state.json')
        digest = describe(self.working / '.deleted/a.jpg')['sha256']
        self.assertTrue(state['known'][digest]['rejected'])
        self.assertTrue(state['years']['2026']['finished'])
        self.assertTrue(all('active_trash' not in e for e in state['years']['2026']['entities'].values()))


if __name__ == '__main__':
    unittest.main()
