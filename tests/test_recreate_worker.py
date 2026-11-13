"""Worker recreation tests use disposable archives and fake Proxmox calls."""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'lib'))
from recreate_worker import Proxmox, recreate
from source_sync import SyncError, bundles, inventory


class Coordinator:
    pass


class FakeProxmox:
    instances = []
    error = None

    def __init__(self, remote):
        self.remote = remote
        self.events = []
        self.__class__.instances.append(self)

    def preflight(self, required_bytes):
        self.events.append('preflight')
        if self.error == 'occupied':
            raise SyncError('Container ID is already in use')
        if self.error == 'resources':
            raise SyncError('Storage unavailable')

    def create(self):
        self.events.append('create')

    def install(self, tool, host):
        self.events.append('install')
        if self.error == 'install':
            raise OSError('installation interrupted')

    def restore(self, archive, year, expected):
        self.events.append('restore ' + year)
        if self.error == 'verify':
            raise SyncError('Verification failed')
        destination = Path(self.remote['working_root']) / year
        shutil.copytree(Path(archive) / year, destination)
        self.events.append('verified')


class RecreateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / 'archive'
        self.state_dir = self.root / 'state'
        self.work = self.root / 'working'
        self.archive.mkdir(); self.state_dir.mkdir(); self.work.mkdir()
        year = self.archive / '2026'
        (year / '.deleted').mkdir(parents=True)
        (year / 'kept.jpg').write_bytes(b'kept')
        (year / 'kept.jpg.xmp').write_bytes(b'metadata')
        (year / '.deleted/rejected.jpg').write_bytes(b'rejected')
        entities = {str(i): {'a': bundle, 'w': bundle} for i, bundle in enumerate(bundles(inventory(year)).values())}
        self.app = Coordinator()
        self.app.archive, self.app.directory, self.app.tool = self.archive, self.state_dir, PROJECT
        self.app.state = {'years': {'2026': {'finished': True, 'entities': entities}}}
        self.app.config = {'remote': {'host': 'host', 'container': 102, 'user': 'photo-triage',
                                      'tool_root': '/opt/photo-triage', 'working_root': str(self.work)},
                           'web_host': '192.0.2.10'}
        FakeProxmox.instances.clear(); FakeProxmox.error = None

    def run_recreate(self):
        return recreate(self.app, ['2026'], FakeProxmox)

    def test_restores_selected_year_and_rejections_without_changing_state(self):
        state = copy.deepcopy(self.app.state)
        result = self.run_recreate()
        self.assertIn('stopped', result)
        self.assertEqual((self.work / '2026/.deleted/rejected.jpg').read_bytes(), b'rejected')
        self.assertEqual((self.work / '2026/kept.jpg.xmp').read_bytes(), b'metadata')
        self.assertEqual(self.app.state, state)
        self.assertEqual(FakeProxmox.instances[0].events, ['preflight', 'create', 'install', 'restore 2026', 'verified'])

    def test_pending_transactions_and_archive_changes_block_before_remote_access(self):
        for suffix in ('pending', 'add.pending'):
            with self.subTest(suffix=suffix):
                pending = self.state_dir / f'2026.{suffix}.json'
                pending.write_text('{}')
                with self.assertRaisesRegex(SyncError, 'pending transaction'):
                    self.run_recreate()
                pending.unlink()
        (self.archive / '2026/kept.jpg').write_bytes(b'changed')
        with self.assertRaisesRegex(SyncError, 'differs'):
            self.run_recreate()
        self.assertEqual(FakeProxmox.instances, [])

    def test_preflight_does_not_create_when_occupied_or_resources_unavailable(self):
        for error in ('occupied', 'resources'):
            with self.subTest(error=error):
                FakeProxmox.error = error
                with self.assertRaises(SyncError):
                    self.run_recreate()
                self.assertEqual(FakeProxmox.instances[-1].events, ['preflight'])

    def test_interruption_and_verification_failure_leave_worker_for_inspection(self):
        for error in ('install', 'verify'):
            with self.subTest(error=error):
                FakeProxmox.error = error
                with self.assertRaisesRegex(SyncError, 'retained for inspection'):
                    self.run_recreate()
                self.assertFalse((self.work / '2026').exists())

    def test_existing_container_id_refused_by_real_preflight(self):
        worker = Proxmox(self.app.config['remote'])
        with patch.object(worker, 'command', return_value=json.dumps([{'vmid': 102}]).encode()) as command:
            with self.assertRaisesRegex(SyncError, 'already in use'):
                worker.preflight(0)
        self.assertEqual(command.call_count, 1)

    def test_preflight_rejects_duplicate_mac_and_insufficient_storage(self):
        worker = Proxmox(self.app.config['remote'])
        resources = json.dumps([{'vmid': 100, 'node': 'pve', 'type': 'lxc'}]).encode()
        with patch.object(worker, 'command', side_effect=[resources, b'{"net0":"hwaddr=BC:24:11:48:AF:CF"}']):
            with self.assertRaisesRegex(SyncError, 'MAC address'):
                worker.preflight(1)
        stores = json.dumps([{'storage': 'vmdata', 'active': 1, 'avail': 10}]).encode()
        with patch.object(worker, 'command', side_effect=[b'[]', b'pve\n', stores]):
            with self.assertRaisesRegex(SyncError, 'lacks space'):
                worker.preflight(11)

    def test_failed_remote_verification_never_publishes_staged_year(self):
        worker = Proxmox(self.app.config['remote'])
        expected = inventory(self.archive / '2026')
        with patch.object(worker, 'container', side_effect=[b'', b'{}']) as call, patch.object(worker, 'transfer'):
            with self.assertRaisesRegex(SyncError, 'Verification failed'):
                worker.restore(self.archive, '2026', expected)
        self.assertEqual(call.call_count, 2)

    def test_verified_restore_uses_no_clobber_and_marks_the_year_managed(self):
        worker = Proxmox(self.app.config['remote'])
        expected = inventory(self.archive / '2026')
        with patch.object(worker, 'container', side_effect=[b'', json.dumps(expected).encode(), b'', b'', b'', b'']) as call, patch.object(worker, 'transfer'):
            worker.restore(self.archive, '2026', expected)
        commands = [item.args for item in call.call_args_list]
        self.assertIn('mv -T -n', commands[3][2])
        self.assertEqual(commands[4][:3], ('runuser', '-u', 'photo-triage'))
        self.assertTrue(commands[4][-1].endswith('/2026/.sync-managed.json'))

    def test_container_creation_uses_requested_resources(self):
        worker = Proxmox(self.app.config['remote'])
        with patch.object(worker, 'command', return_value=b'') as command:
            worker.create()
        create = command.call_args_list[0].args[0]
        self.assertEqual(create[create.index('--cores') + 1], '4')
        self.assertEqual(create[create.index('--memory') + 1], '12288')
        self.assertEqual(create[create.index('--rootfs') + 1], 'vmdata:1024')


class ManagedGuideTests(unittest.TestCase):
    def test_workflows_dispatch_and_recover_after_failure(self):
        from unittest.mock import MagicMock
        import sync_coordinator
        app = MagicMock()
        app.scan.return_value = ([], [], [])
        with tempfile.TemporaryDirectory() as tmp:
            app.archive = Path(tmp)
            (app.archive / '2026').mkdir()
            app.state = {'years': {'2026': {'finished': True}}}
            app.directory = Path(tmp)
            app.start.side_effect = SyncError('start failed')
            worker = MagicMock()
            worker.call.return_value = 'ok'
            app.client_factory.return_value.__enter__.return_value = worker
            # Review/start (fails), publish/review, manage/status, exit.
            answers = iter(['1', '1', '1', '0', '2', '2', '1', '0', '3', '1', '1', '0', '0'])
            with patch.object(sys.stdin, 'isatty', return_value=True), patch('builtins.input', side_effect=lambda _: next(answers)), patch.object(sync_coordinator, 'say') as say, patch('builtins.print'):
                sync_coordinator.guide(app)
            app.start.assert_called_once_with('2026', True)
            self.assertIn('start failed', str(say.call_args))
            commands = [call.kwargs['command'] for call in worker.call.call_args_list]
            self.assertEqual(commands, ['review', 'status'])

    def test_recreate_is_available_without_scanning_sources(self):
        from unittest.mock import MagicMock
        import sync_coordinator
        app = MagicMock()
        app.state = {'years': {'2026': {'finished': True}}}
        app.config = {'remote': {'container': 102}}
        answers = iter(['3', '3', '2026', 'y', '0', '0'])
        with patch.object(sys.stdin, 'isatty', return_value=True), patch('builtins.input', side_effect=lambda _: next(answers)), patch('recreate_worker.recreate', return_value='done') as run, patch('builtins.print'):
            sync_coordinator.guide(app)
        run.assert_called_once_with(app, ['2026'])
        app.scan.assert_not_called()


if __name__ == '__main__':
    unittest.main()
