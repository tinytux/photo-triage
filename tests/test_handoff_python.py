"""Location handoff uses disposable storage and keeps prior generations."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import handoff
from handoff import Handoff
from source_sync import LocalStore, SyncError, inventory


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.archive = self.root / 'archive/2026'
        self.work = self.root / 'work'
        self.stacks = self.root / 'stacks'
        self.state = self.root / 'state'
        for path in (self.archive, self.work, self.stacks, self.state): path.mkdir(parents=True)
        (self.archive / 'a.jpg').write_bytes(b'published')
        (self.archive / '.deleted').mkdir()
        (self.archive / '.deleted/rejected.jpg').write_bytes(b'rejected')
        (self.work / '2026').mkdir()
        (self.work / '2026/old.jpg').write_bytes(b'old working')
        (self.stacks / '2026').mkdir()
        (self.stacks / '2026/database').write_bytes(b'old database')
        self.handoff = Handoff('2026', self.archive, self.work, self.stacks, self.state,
                               stack_inactive=lambda: True)

    def test_previous_generation_is_retained_and_new_copy_verified(self):
        expected = inventory(self.archive)
        self.handoff.prepare(expected)
        result = self.handoff.resume()
        self.assertEqual(inventory(result['working']), expected)
        self.assertEqual((result['previous_working'] / 'old.jpg').read_bytes(), b'old working')
        self.assertEqual((result['previous_stack'] / 'database').read_bytes(), b'old database')
        self.assertFalse(self.handoff.journal.exists())

    def test_interrupted_swap_can_resume_without_losing_old_generation(self):
        self.handoff.prepare(inventory(self.archive))
        original = handoff._rename_new
        count = 0
        def fail_second(source, destination):
            nonlocal count
            count += 1
            if count == 2: raise OSError('interrupted')
            original(source, destination)
        with patch.object(handoff, '_rename_new', side_effect=fail_second):
            with self.assertRaises(OSError): self.handoff.resume()
        self.assertTrue(self.handoff.journal.exists())
        result = self.handoff.resume()
        self.assertEqual((result['working'] / 'a.jpg').read_bytes(), b'published')
        self.assertEqual((result['previous_working'] / 'old.jpg').read_bytes(), b'old working')
        self.assertEqual((result['previous_stack'] / 'database').read_bytes(), b'old database')

    def test_archive_change_or_active_stack_refuses_swap(self):
        self.handoff.prepare(inventory(self.archive))
        (self.archive / 'a.jpg').write_bytes(b'changed')
        with self.assertRaisesRegex(SyncError, 'changed'):
            self.handoff.resume()
        self.assertEqual((self.work / '2026/old.jpg').read_bytes(), b'old working')
        self.handoff.stack_inactive = lambda: False
        with self.assertRaisesRegex(SyncError, 'stopped'):
            self.handoff.resume()
        self.assertEqual((self.stacks / '2026/database').read_bytes(), b'old database')

    def test_remote_staging_uses_verified_uploaded_blobs(self):
        expected = inventory(self.archive)
        store = LocalStore(self.work / '2026', self.root / 'blob-cache')
        for path, entry in expected.items():
            store.cache_file(self.archive / path, entry)
        remote = Handoff('2026', None, self.work, self.stacks, self.state,
                         stack_inactive=lambda: True)
        remote.prepare_from_store(store, expected)
        result = remote.resume()
        self.assertEqual(inventory(result['working']), expected)
        self.assertEqual((result['previous_working'] / 'old.jpg').read_bytes(), b'old working')


if __name__ == '__main__':
    unittest.main()
