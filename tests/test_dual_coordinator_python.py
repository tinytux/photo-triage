"""Location switching uses real disposable worker files, never real photos."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'lib'))
from dual_coordinator import DualCoordinator
from source_sync import SyncError
from sync_coordinator import Coordinator


class DualTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tool = self.root / 'tool'
        self.archive = self.root / 'archive'
        self.phone = self.root / 'phone'
        self.state = self.root / 'state'
        for path in (self.tool, self.archive / '2026', self.phone, self.state): path.mkdir(parents=True)
        shutil.copytree(PROJECT / 'lib', self.tool / 'lib', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        (self.archive / '2026/a.jpg').write_bytes(b'published')
        (self.archive / '2026/.deleted').mkdir()
        (self.archive / '2026/.deleted/rejected.jpg').write_bytes(b'rejected')
        self.profile = {'archive_root': str(self.archive), 'state_root': str(self.state),
                        'sources': [{'id': 'phone', 'path': str(self.phone)}],
                        'remote': {'host': 'host', 'container': 102, 'user': 'photo-triage',
                                   'tool_root': '/opt/photo-triage', 'working_root': '/srv/photos'}}
        self.app = DualCoordinator(self.profile, self.tool)

    def test_local_start_seeds_fresh_copy_and_preserves_prior_generation(self):
        old = self.tool / 'working/2026'
        old.mkdir(parents=True)
        (old / 'old.jpg').write_bytes(b'old')
        with patch.object(Coordinator, 'start') as start:
            self.app.start_review('2026', 'local')
        start.assert_called_once_with('2026', False)
        self.assertEqual((old / 'a.jpg').read_bytes(), b'published')
        self.assertEqual((old / '.deleted/rejected.jpg').read_bytes(), b'rejected')
        backups = list((self.tool / 'working/.photo-triage-retired/2026').glob('*/old.jpg'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b'old')
        with self.app.location_store.locked() as locations:
            self.assertEqual(locations.status('2026')['phase'], 'active')

    def test_switch_requires_completed_publication(self):
        with self.app.location_store.locked() as locations:
            locations.begin('2026', 'remote')
            locations.set_phase('2026', 'active')
        with self.assertRaisesRegex(SyncError, 'Finish and publish'):
            self.app.start_review('2026', 'local')
        self.assertFalse((self.tool / 'working/2026').exists())

    def test_failed_start_retains_starting_location_for_retry(self):
        with patch.object(self.app, '_seed_worker') as seed, \
             patch.object(Coordinator, 'start', side_effect=SyncError('offline')):
            with self.assertRaises(SyncError):
                self.app.start_review('2026', 'remote')
        with self.app.location_store.locked() as locations:
            self.assertEqual(locations.status('2026')['phase'], 'starting')
            self.assertTrue(locations.status('2026')['seeded'])
        with patch.object(self.app, '_seed_worker') as retry_seed, patch.object(Coordinator, 'start'):
            self.app.start_review('2026', 'remote')
        retry_seed.assert_not_called()

    def test_other_year_pending_transaction_blocks_location_changes(self):
        pending = self.state / '2025.active.pending.json'
        pending.write_text('{}')
        with self.assertRaisesRegex(SyncError, 'pending'):
            self.app.start_review('2026', 'local')
        self.assertFalse((self.tool / 'working/2026').exists())

    def test_reopening_coordinator_remembers_remote_session_without_stopping_it(self):
        with self.app.location_store.locked() as locations:
            locations.begin('2026', 'remote')
            locations.set_phase('2026', 'active')
        with patch('dual_coordinator.Client') as client:
            reopened = DualCoordinator(self.profile, self.tool, client_factory=client)
            with reopened.location_store.locked() as locations:
                self.assertEqual(locations.status('2026')['location'], 'remote')
                self.assertEqual(locations.status('2026')['phase'], 'active')
            client.assert_not_called()

    def test_failed_resume_does_not_reseed_an_existing_session(self):
        with self.app.location_store.locked() as locations:
            locations.begin('2026', 'remote')
            locations.set_phase('2026', 'active')
        with patch.object(Coordinator, 'start'), \
             patch.object(self.app, '_clear_active_baseline', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError): self.app.start_review('2026', 'remote')
        with patch.object(Coordinator, 'start'), patch.object(self.app, '_seed_worker') as seed:
            self.app.start_review('2026', 'remote')
        seed.assert_not_called()


if __name__ == '__main__':
    unittest.main()
