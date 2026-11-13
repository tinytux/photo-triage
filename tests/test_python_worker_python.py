"""Managed Python worker dispatch with a fake year runtime."""
from pathlib import Path
import json
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from python_worker import PythonWorker
from sync_coordinator import Client
from source_sync import LocalStore, SyncError, describe


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = MagicMock()
        self.runtime.stack.activity.return_value = 'inactive'
        self.worker = PythonWorker(self.root / 'working', self.root / 'tool', '2026',
                                   runtime_factory=lambda settings, year: self.runtime)

    def test_worker_dispatches_without_shell(self):
        self.runtime.start.return_value = 'started'
        self.assertEqual(self.worker.dispatch({'method': 'command', 'command': 'start'}), 'started')
        self.runtime.start.assert_called_once_with(self.root / 'working')
        self.worker.action('sync_prepare_year', str(self.root / 'working'))
        self.runtime.prepare.assert_called_once_with(self.root / 'working')
        self.worker.action('sync_commit_year', '--keep')
        self.runtime.commit.assert_called_once_with(cleanup=False)

    def test_restore_requires_pause_and_confirmation(self):
        self.runtime.stack.activity.return_value = 'active'
        with self.assertRaises(SyncError):
            self.worker.action('cmd_restore', '--yes', '--', 'a.jpg')
        self.runtime.stack.activity.return_value = 'inactive'
        with self.assertRaises(SyncError):
            self.worker.action('cmd_restore', '--', 'a.jpg')
        self.runtime.checkpoints.restore.assert_not_called()

    def test_python_worker_protocol_transfers_binary_files(self):
        config = {'working_root': str(self.root / 'working')}
        self.root.joinpath('working').mkdir()
        tool = self.root / 'tool'
        tool.mkdir()
        shutil.copytree(Path(__file__).resolve().parents[1] / 'lib', tool / 'lib',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        source = self.root / 'asset.jpg'
        source.write_bytes(b'photo\x00\n{"method":"not a command"}')
        local = LocalStore(self.root / 'archive/2026', self.root / 'cache')
        entry = describe(source)
        local.cache_file(source, entry)
        with Client(config, tool, '2026') as client:
            self.assertEqual(client.call('inventory'), {})
            client.upload(entry, local)
            transaction = 'd' * 32
            client.call('begin', transaction=transaction)
            client.call('apply', transaction=transaction, before={}, after={'asset.jpg': entry})
            self.assertEqual(client.call('inventory')['asset.jpg']['sha256'], entry['sha256'])
            client.call('end', transaction=transaction)

    def test_python_worker_handoff_preserves_old_generation(self):
        working = self.root / 'working'
        (working / '2026').mkdir(parents=True)
        (working / '2026/old.jpg').write_bytes(b'old working')
        tool = self.root / 'tool'
        tool.mkdir()
        shutil.copytree(Path(__file__).resolve().parents[1] / 'lib', tool / 'lib',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        old_state = tool / 'snapshots/2026/.workflow.json'
        old_state.parent.mkdir(parents=True)
        old_state.write_text(json.dumps({'photoPath': '/previous/archive/2026', 'finished': False}))
        source = self.root / 'new.jpg'
        source.write_bytes(b'published')
        cache = LocalStore(self.root / 'archive/2026', self.root / 'cache')
        entry = describe(source)
        cache.cache_file(source, entry)
        with Client({'working_root': str(working)}, tool, '2026') as client:
            client.upload(entry, cache)
            client.call('handoff-stage', files={'new.jpg': entry})
            result = client.call('handoff-resume')
        self.assertEqual((working / '2026/new.jpg').read_bytes(), b'published')
        self.assertEqual((Path(result['previous_working']) / 'old.jpg').read_bytes(), b'old working')
        state = json.loads(old_state.read_text())
        self.assertEqual(state['photoPath'], str(working / '2026'))
        history = list((tool / 'snapshots/2026/.handoff-history').glob('*.json'))
        self.assertEqual(json.loads(history[0].read_text())['workflow']['photoPath'], '/previous/archive/2026')


if __name__ == '__main__':
    unittest.main()
