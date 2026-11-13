"""Durable Python Trash preservation with disposable data."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from checkpoints import Checkpoints
from source_sync import SyncError, read_json
from trash_preservation import TrashPreserver
import trash_preservation


class TrashTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'archive/2026'
        self.root.mkdir(parents=True)
        (self.root / 'a.jpg').write_bytes(b'photo')
        (self.root / 'a.jpg.xmp').write_bytes(b'metadata')
        self.manager = TrashPreserver(Checkpoints(self.base / 'snapshots', self.base / 'stacks'))
        self.plan = {'version': 1, 'photoPath': str(self.root), 'complete': False, 'entries': [
            {'source': 'a.jpg', 'destination': '.deleted/a.jpg', 'action': 'move', 'done': False},
            {'source': 'a.jpg.xmp', 'destination': '.deleted/a.jpg.xmp', 'action': 'copy', 'done': False}]}

    def test_preserves_copy_and_move_with_independent_checkpoint(self):
        manifest = self.manager.apply('2026', self.root, self.plan)
        state = read_json(manifest)
        self.assertTrue(state['complete'])
        self.assertEqual((self.root / '.deleted/a.jpg').read_bytes(), b'photo')
        self.assertFalse((self.root / 'a.jpg').exists())
        self.assertTrue((self.root / 'a.jpg.xmp').exists())
        self.assertEqual((Path(state['checkpoint']) / 'a.jpg').read_bytes(), b'photo')
        self.assertIsNone(self.manager.pending('2026'))

    def test_collision_fails_before_any_move_or_checkpoint(self):
        (self.root / '.deleted').mkdir()
        (self.root / '.deleted/a.jpg').write_bytes(b'other')
        with self.assertRaises(SyncError):
            self.manager.apply('2026', self.root, self.plan)
        self.assertEqual((self.root / 'a.jpg').read_bytes(), b'photo')
        self.assertEqual(self.manager.checkpoints.list('2026'), [])

    def test_interrupted_move_resumes_from_journal(self):
        real_write = trash_preservation.atomic_json
        calls = 0
        def interrupt(path, value):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('simulated interruption')
            return real_write(path, value)
        with patch.object(trash_preservation, 'atomic_json', side_effect=interrupt):
            with self.assertRaises(OSError):
                self.manager.apply('2026', self.root, self.plan)
        pending = self.manager.pending('2026')
        self.assertIsNotNone(pending)
        self.manager.apply('2026', self.root, read_json(pending), pending)
        self.assertEqual((self.root / '.deleted/a.jpg').read_bytes(), b'photo')
        self.assertIsNone(self.manager.pending('2026'))

    def test_unsafe_path_is_rejected(self):
        self.plan['entries'][0]['source'] = '../outside'
        self.plan['entries'][0]['destination'] = '.deleted/../outside'
        with self.assertRaises(SyncError):
            self.manager.apply('2026', self.root, self.plan)

    def test_retry_refuses_changed_destination_and_missing_checkpoint(self):
        real_write = trash_preservation.atomic_json
        calls = 0
        def interrupt(path, value):
            nonlocal calls
            calls += 1
            if calls == 2: raise OSError('interrupted')
            return real_write(path, value)
        with patch.object(trash_preservation, 'atomic_json', side_effect=interrupt):
            with self.assertRaises(OSError): self.manager.apply('2026', self.root, self.plan)
        pending = self.manager.pending('2026')
        state = read_json(pending)
        (self.root / '.deleted/a.jpg').write_bytes(b'changed')
        with self.assertRaisesRegex(SyncError, 'destination differs'):
            self.manager.apply('2026', self.root, state, pending)
        self.assertTrue(pending.exists())
        (self.root / '.deleted/a.jpg').write_bytes(b'photo')
        state['checkpoint'] = str(self.base / 'missing-checkpoint')
        with self.assertRaisesRegex(SyncError, 'checkpoint is missing'):
            self.manager.apply('2026', self.root, state, pending)


if __name__ == '__main__':
    unittest.main()
