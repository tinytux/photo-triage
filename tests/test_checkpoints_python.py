"""Python checkpoint tests operate only on disposable archives."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from checkpoints import Checkpoints, safe_recovery_path
from source_sync import SyncError


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.live = self.root / 'archive/2026'
        self.live.mkdir(parents=True)
        self.checkpoints = Checkpoints(self.root / 'snapshots', self.root / 'stacks')
        (self.live / 'a.jpg').write_bytes(b'first')
        (self.live / 'unchanged.jpg').write_bytes(b'unchanged')

    def test_checkpoints_detect_same_size_edits_and_reuse_unchanged_files(self):
        first = self.checkpoints.take('2026', self.live)
        source = self.live / 'a.jpg'
        old_stat = source.stat()
        source.write_bytes(b'other')
        os.utime(source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        second = self.checkpoints.take('2026', self.live)
        self.assertNotEqual(first, second)
        self.assertEqual((first / 'a.jpg').read_bytes(), b'first')
        self.assertEqual((second / 'a.jpg').read_bytes(), b'other')
        self.assertEqual((first / 'unchanged.jpg').stat().st_ino, (second / 'unchanged.jpg').stat().st_ino)
        self.assertEqual(self.checkpoints.changes(self.live, first)['modified'], ['a.jpg'])

    def test_restore_takes_recovery_checkpoint_and_protects_existing(self):
        first = self.checkpoints.take('2026', self.live)
        (self.live / 'a.jpg').write_bytes(b'new')
        with self.assertRaises(SyncError):
            self.checkpoints.restore('2026', self.live, first.resolve(), ['a.jpg'])
        recovery = self.checkpoints.restore('2026', self.live, first.resolve(), ['a.jpg'], overwrite=True)
        self.assertEqual((self.live / 'a.jpg').read_bytes(), b'first')
        self.assertEqual((recovery / 'a.jpg').read_bytes(), b'new')

    def test_paths_and_overlapping_storage_are_rejected(self):
        with self.assertRaises(SyncError):
            safe_recovery_path(self.live, '../escape')
        (self.live / 'link').symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(SyncError):
            safe_recovery_path(self.live, 'link/file')
        overlapping = Checkpoints(self.live / 'snapshots', self.root / 'stacks')
        with self.assertRaises(SyncError):
            overlapping.take('2026', self.live)

    def test_concurrent_snapshots_are_unique_and_failed_snapshots_are_hidden(self):
        created, errors = [], []
        def take():
            try: created.append(self.checkpoints.take('2026', self.live))
            except Exception as exc: errors.append(exc)
        threads = [threading.Thread(target=take) for _ in range(3)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(set(created)), 3)
        with patch('checkpoints.subprocess.run', side_effect=OSError('copy failed')):
            with self.assertRaises(OSError): self.checkpoints.take('2026', self.live)
        self.assertEqual(len(self.checkpoints.list('2026')), 3)
        self.assertFalse(any(p.name.startswith('.pending-') for p in (self.root / 'snapshots/2026').iterdir()))

    def test_restore_rejects_unsafe_and_symlink_paths_before_checkpoint(self):
        first = self.checkpoints.take('2026', self.live)
        (self.live / 'link').symlink_to(self.root, target_is_directory=True)
        callbacks = []
        for path in ('../outside', '/absolute', 'link/file', 'a//b'):
            with self.subTest(path=path), self.assertRaises(SyncError):
                self.checkpoints.restore('2026', self.live, first, [path], on_checkpoint=lambda: callbacks.append(True))
        self.assertEqual(len(self.checkpoints.list('2026')), 1)
        self.assertEqual(callbacks, [])

    def test_review_preserves_unusual_names_and_symlink_changes(self):
        name = 'line\nbreak$ and \\backslash.jpg'
        (self.live / name).write_bytes(b'unusual')
        (self.live / 'link').symlink_to('a.jpg')
        first = self.checkpoints.take('2026', self.live)
        (self.live / name).unlink()
        (self.live / 'link').unlink()
        (self.live / 'link').symlink_to('unchanged.jpg')
        changes = self.checkpoints.changes(self.live, first)
        self.assertEqual(changes['deleted'], [name])
        self.assertEqual(changes['modified'], ['link'])


if __name__ == '__main__':
    unittest.main()
