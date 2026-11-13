"""Per-year location state tests do not access a live worker."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from review_locations import ReviewLocations
from source_sync import SyncError


class LocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)

    def test_remote_review_survives_coordinator_exit_and_requires_finish_to_switch(self):
        locations = ReviewLocations(self.path)
        with locations.locked():
            locations.begin('2026', 'remote')
            locations.set_phase('2026', 'active')
        with ReviewLocations(self.path).locked() as reconnected:
            self.assertEqual(reconnected.status('2026'), {'location': 'remote', 'phase': 'active'})
            with self.assertRaisesRegex(SyncError, 'Finish and publish'):
                reconnected.begin('2026', 'local')
            reconnected.set_phase('2026', 'paused')
            with self.assertRaises(SyncError):
                reconnected.set_phase('2026', 'finished')
            reconnected.set_phase('2026', 'finished', published=True)
            reconnected.begin('2026', 'local')
            reconnected.set_phase('2026', 'active')
        with ReviewLocations(self.path).locked() as result:
            self.assertEqual(result.status('2026'), {'location': 'local', 'phase': 'active'})

    def test_pending_transaction_and_concurrent_operation_refuse_changes(self):
        locations = ReviewLocations(self.path)
        with locations.locked():
            with self.assertRaisesRegex(SyncError, 'pending'):
                locations.begin('2026', 'remote', pending=True)
            with self.assertRaisesRegex(SyncError, 'Another review'):
                with ReviewLocations(self.path).locked():
                    pass
        self.assertFalse((self.path / '.review-locations.json').exists())

    def test_unfinished_start_remembers_its_location(self):
        with ReviewLocations(self.path).locked() as locations:
            locations.begin('2026', 'remote')
        with ReviewLocations(self.path).locked() as locations:
            with self.assertRaises(SyncError):
                locations.begin('2026', 'local')
            locations.begin('2026', 'remote')


if __name__ == '__main__':
    unittest.main()
