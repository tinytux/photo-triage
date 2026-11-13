"""Python Immich client tests use fake API responses, never a live server."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from immich_api import ImmichClient
from source_sync import SyncError


class FakeImmich(ImmichClient):
    def __init__(self):
        super().__init__('http://localhost:2026', 'admin@local', 'secret')
        self.token = 'token'
        self.requests = []
        self.library_data = {'id': 'library', 'importPaths': ['/import/2026'], 'exclusionPatterns': ['existing']}
        self.trash = {'enabled': True, 'days': 36500}
        self.tagged = []
        self.items = []

    def call(self, method, endpoint, data=None):
        self.requests.append((method, endpoint, data))
        if endpoint == 'libraries': return [dict(self.library_data)]
        if endpoint == 'admin/config': return {'trash': dict(self.trash)}
        if endpoint == 'tags': return [{'id': 'fav', 'value': 'Favorite'}]
        if endpoint == 'libraries/library' and method == 'PUT':
            self.library_data['exclusionPatterns'] = data['exclusionPatterns']; return {}
        if endpoint.startswith('tags/fav/assets'):
            return [{'id': identity, 'success': True} for identity in data['ids']]
        return {}

    def assets(self, library, *, tag=None):
        return self.tagged if tag else self.items

    def wait_for_jobs(self, queues=('library', 'metadataExtraction', 'sidecar')):
        self.requests.append(('WAIT', '', None))


class ImmichTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'favorites.json'
        self.api = FakeImmich()

    def test_safety_adds_exclusion_without_losing_existing_patterns(self):
        self.assertEqual(self.api.ensure_safety('2026'), 'library')
        self.assertEqual(set(self.api.library_data['exclusionPatterns']), {'existing', '**/.deleted/**'})
        self.assertIn(('POST', 'libraries/library/scan', {}), self.api.requests)

    def test_favorites_restore_once_and_export_edits(self):
        self.state.write_text(json.dumps({'libraryId': 'library', 'assets': {'unfavorite': True}}))
        self.api.items = [{'id': 'restore', 'isFavorite': False}, {'id': 'unfavorite', 'isFavorite': False},
                          {'id': 'new-favorite', 'isFavorite': True}]
        self.api.tagged = [{'id': 'restore'}, {'id': 'unfavorite'}]
        self.api.synchronize_favorites('2026', self.state)
        self.assertIn(('PUT', 'assets', {'ids': ['restore'], 'isFavorite': True}), self.api.requests)
        self.assertIn(('PUT', 'tags/fav/assets', {'ids': ['new-favorite']}), self.api.requests)
        self.assertIn(('DELETE', 'tags/fav/assets', {'ids': ['unfavorite']}), self.api.requests)
        self.assertEqual(json.loads(self.state.read_text())['assets']['restore'], True)
        self.assertEqual(sum(request[0] == 'WAIT' for request in self.api.requests), 2)

    def test_failed_tag_update_does_not_write_state(self):
        self.api.items = [{'id': 'a', 'isFavorite': True}]
        original = self.api.call
        def fail(method, endpoint, data=None):
            if endpoint == 'tags/fav/assets': return [{'id': 'a', 'success': False}]
            return original(method, endpoint, data)
        with patch.object(self.api, 'call', side_effect=fail):
            with self.assertRaises(SyncError):
                self.api.synchronize_favorites('2026', self.state)
        self.assertFalse(self.state.exists())

    def test_invalid_search_page_is_rejected(self):
        client = ImmichClient('http://localhost:2026', 'admin@local', 'secret')
        with patch.object(client, 'call', return_value={'assets': {'items': [], 'nextPage': '1'}}):
            with self.assertRaises(SyncError):
                client.assets('library')

    def test_favorite_tag_updates_are_batched_and_all_results_checked(self):
        identities = [str(index) for index in range(1001)]
        self.api._update('PUT', 'tags/fav/assets', identities)
        batches = [data['ids'] for method, endpoint, data in self.api.requests if endpoint == 'tags/fav/assets']
        self.assertEqual([len(batch) for batch in batches], [500, 500, 1])
        with patch.object(self.api, 'call', return_value=[{'id': '0', 'success': False}]):
            with self.assertRaises(SyncError):
                self.api._update('PUT', 'tags/fav/assets', ['0'])

    def test_failed_or_malformed_jobs_abort_before_completion(self):
        client = ImmichClient('http://localhost:2026', 'admin@local', 'secret', timeout=1)
        bad = {'name': 'library', 'isPaused': False,
               'statistics': {'active': 0, 'waiting': 0, 'delayed': 0, 'paused': 0, 'failed': 1}}
        with patch.object(client, 'call', return_value=bad):
            with self.assertRaisesRegex(SyncError, 'failed jobs'):
                client.wait_for_jobs(('library',))
        with patch.object(client, 'call', return_value={}):
            with self.assertRaisesRegex(SyncError, 'Cannot verify'):
                client.wait_for_jobs(('library',))


if __name__ == '__main__':
    unittest.main()
