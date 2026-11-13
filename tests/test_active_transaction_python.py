"""Active-review file transactions use disposable local/worker trees."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'lib'))
from active_sync import plan_active_sync, state_after_active
from active_transaction import ActiveTransaction
from source_sync import SyncError, bundles, inventory, read_json
from test_source_sync import FakeClient


class ActiveTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.archive = self.root / 'archive/2026'
        self.working = self.root / 'working/2026'
        self.tool = self.root / 'tool'
        for directory in (self.archive, self.working, self.tool): directory.mkdir(parents=True)
        (self.archive / 'a.jpg').write_bytes(b'photo')
        (self.working / 'a.jpg').write_bytes(b'photo')
        (self.archive / 'new.jpg').write_bytes(b'new photo')
        self.state = self.root / 'state'
        self.transaction = ActiveTransaction('2026', self.archive, self.state)
        self.client = FakeClient({'working_root': str(self.working.parent)}, self.tool, '2026')
        before_archive, before_worker = inventory(self.archive), inventory(self.working)
        baseline = {'a.jpg': {'worker_sha256': before_worker['a.jpg']['sha256'],
                              'archive_paths': {'a.jpg': before_archive['a.jpg']['sha256']}}}
        plan = plan_active_sync(before_archive, before_worker, baseline, {'a.jpg': 'move'})
        self.transaction.prepare(plan, before_archive, before_worker)

    def test_sync_keeps_immich_trash_original_and_uploads_laptop_addition(self):
        self.transaction.resume(self.client)
        self.assertEqual((self.archive / '.deleted/a.jpg').read_bytes(), b'photo')
        self.assertFalse((self.archive / 'a.jpg').exists())
        self.assertEqual((self.working / 'a.jpg').read_bytes(), b'photo')
        self.assertEqual((self.working / 'new.jpg').read_bytes(), b'new photo')
        self.assertTrue(self.transaction.journal.exists())
        self.transaction.commit()
        self.assertFalse(self.transaction.journal.exists())
        self.assertEqual(read_json(self.transaction.baseline)['files']['a.jpg']['trash_action'], 'move')

    def test_commit_refuses_unapplied_transaction(self):
        with self.assertRaises(SyncError):
            self.transaction.commit()
        self.assertTrue(self.transaction.journal.exists())

    def test_interruption_after_worker_upload_resumes_without_losing_files(self):
        with patch.object(self.transaction.store, 'apply', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.transaction.resume(self.client)
        self.assertTrue(self.transaction.journal.exists())
        self.assertEqual((self.working / 'a.jpg').read_bytes(), b'photo')
        self.assertEqual((self.working / 'new.jpg').read_bytes(), b'new photo')
        self.transaction.resume(self.client)
        self.assertTrue(self.transaction.journal.exists())
        self.transaction.commit()
        self.assertFalse(self.transaction.journal.exists())
        self.assertEqual((self.archive / '.deleted/a.jpg').read_bytes(), b'photo')
        self.assertEqual((self.working / 'a.jpg').read_bytes(), b'photo')

    def test_recorded_trash_can_be_restored_during_a_later_sync(self):
        initial = inventory(self.archive)
        original = bundles({'a.jpg': initial['a.jpg']})['a.jpg']
        state = {'years': {'2026': {'entities': {'photo-id': {'a': original, 'w': original}}}}, 'known': {}}
        self.transaction.resume(self.client)
        self.transaction.commit()
        trashed = state_after_active(state, '2026', inventory(self.archive), inventory(self.working), {'a.jpg': 'move'})
        self.assertTrue(trashed['known'][initial['a.jpg']['sha256']]['rejected'])
        before_a, before_w = inventory(self.archive), inventory(self.working)
        previous = read_json(self.transaction.baseline)['files']
        plan = plan_active_sync(before_a, before_w, previous, {})
        self.transaction.prepare(plan, before_a, before_w)
        self.transaction.resume(self.client)
        self.transaction.commit()
        restored = state_after_active(trashed, '2026', inventory(self.archive), inventory(self.working), {})
        self.assertEqual((self.archive / 'a.jpg').read_bytes(), b'photo')
        self.assertFalse((self.archive / '.deleted/a.jpg').exists())
        self.assertFalse(restored['known'][initial['a.jpg']['sha256']]['rejected'])


if __name__ == '__main__':
    unittest.main()
