"""Album synchronization uses synthetic assets and an in-memory Immich API."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from source_albums import _members, source_paths, synchronize
from source_sync import SyncError


class API:
    def __init__(self):
        self.items = [dict(id='a', originalPath='/import/2026/a.jpg', isTrashed=False, isOffline=False),
                      dict(id='b', originalPath='/import/2026/b.jpg', isTrashed=False, isOffline=False),
                      dict(id='t', originalPath='/import/2026/t.jpg', isTrashed=True, isOffline=False)]
        self.albums = {}
        self.changes = []
    def login(self): pass
    def library(self, year): return {'id': 'lib'}
    def wait_for_jobs(self): pass
    def assets(self, library): return self.items
    def call(self, method, endpoint, data=None):
        if endpoint == 'search/metadata':
            album = self.albums[data['albumIds'][0]]
            return {'assets': {'items': [{'id': i} for i in album['members']], 'nextPage': None}}
        if endpoint == 'albums' and method == 'GET':
            return [dict(id=i, albumName=a['name']) for i, a in self.albums.items()]
        if endpoint == 'albums' and method == 'POST':
            identity = str(len(self.albums) + 1)
            self.albums[identity] = {'name': data['albumName'], 'members': set()}
            return {'id': identity}
        parts = endpoint.split('/')
        album = self.albums[parts[1]]
        if method == 'GET':
            return {'assets': [{'id': i} for i in album['members']]}
        self.changes.append((method, parts[1], list(data['ids'])))
        if method == 'PUT': album['members'].update(data['ids'])
        elif method == 'DELETE': album['members'].difference_update(data['ids'])
        return [{'id': i, 'success': True} for i in data['ids']]


class AlbumTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = Path(self.temp.name) / 'albums.json'
        self.api = API()

    def test_first_recorded_source_and_unresolved(self):
        bundle = lambda path, digest: {'path': path, 'media': True, 'files': {'original': {'sha256': digest}}}
        state = {'years': {'2026': {'entities': {'a': {'w': bundle('a.jpg', 'x')},
                                                  'b': {'w': bundle('b.jpg', 'y')},
                                                  'trash': {'w': bundle('.deleted/t.jpg', 'z')}}}},
                 'known': {'x': {'origins': [{'source': 'user2'}, {'source': 'user1'}]},
                           'y': {'origins': []}}}
        paths, complete, missing = source_paths(state, '2026')
        self.assertEqual(paths, {'a.jpg': 'user2'})
        self.assertFalse(complete)
        self.assertEqual(missing, 1)

    def test_idempotence_trash_and_managed_membership(self):
        paths = {'a.jpg': 'user1', 'b.jpg': 'user2', 't.jpg': 'user1'}
        synchronize(self.api, '2026', paths, True, self.registry)
        self.assertEqual(self.api.albums['1']['members'], {'a'})
        self.assertEqual(self.api.albums['2']['members'], {'b'})
        self.api.albums['1']['members'].update({'b', 't'})
        self.api.changes.clear()
        synchronize(self.api, '2026', paths, True, self.registry)
        self.assertEqual(self.api.albums['1']['members'], {'a', 't'})
        self.assertEqual(self.api.albums['2']['members'], {'b'})
        self.assertEqual(self.api.changes, [('DELETE', '1', ['b'])])
        self.api.changes.clear()
        synchronize(self.api, '2026', paths, True, self.registry)
        self.assertEqual(self.api.changes, [])

    def test_incomplete_mapping_never_removes(self):
        synchronize(self.api, '2026', {'a.jpg': 'user1'}, True, self.registry)
        self.api.albums['1']['members'].add('b')
        self.api.changes.clear()
        synchronize(self.api, '2026', {'a.jpg': 'user1', 'missing.jpg': 'user2'}, True, self.registry)
        self.assertEqual(self.api.albums['1']['members'], {'a', 'b'})
        self.assertFalse(any(change[0] == 'DELETE' for change in self.api.changes))

    def test_unaccounted_immich_asset_prevents_removal(self):
        synchronize(self.api, '2026', {'a.jpg': 'user1', 'b.jpg': 'user2'}, True, self.registry)
        self.api.albums['1']['members'].add('b')
        self.api.items.append(dict(id='unindexed', originalPath='/import/2026/unindexed.jpg', isTrashed=False))
        self.api.changes.clear()
        synchronize(self.api, '2026', {'a.jpg': 'user1', 'b.jpg': 'user2'}, True, self.registry)
        self.assertIn('b', self.api.albums['1']['members'])
        self.assertFalse(any(change[0] == 'DELETE' for change in self.api.changes))

    def test_failed_update_can_be_retried_without_duplicate_albums(self):
        call = self.api.call
        def failure(method, endpoint, data=None):
            if method == 'PUT' and endpoint.endswith('/assets'):
                raise SyncError('temporary API failure')
            return call(method, endpoint, data)
        self.api.call = failure
        with self.assertRaisesRegex(SyncError, 'temporary API failure'):
            synchronize(self.api, '2026', {'a.jpg': 'user1', 'b.jpg': 'user2'}, True, self.registry)
        self.api.call = call
        synchronize(self.api, '2026', {'a.jpg': 'user1', 'b.jpg': 'user2'}, True, self.registry)
        self.assertEqual(len(self.api.albums), 2)
        self.assertEqual(self.api.albums['1']['members'], {'a'})
        self.assertEqual(self.api.albums['2']['members'], {'b'})

    def test_existing_unmanaged_album_is_never_taken_over(self):
        self.api.albums['user'] = {'name': 'User1', 'members': {'a'}}
        with self.assertRaisesRegex(SyncError, 'already exists'):
            synchronize(self.api, '2026', {}, True, self.registry)
        self.assertEqual(self.api.albums['user']['members'], {'a'})
        self.assertEqual(len(self.api.albums), 1)

    def test_library_change_never_touches_albums(self):
        synchronize(self.api, '2026', {'a.jpg': 'user1'}, True, self.registry)
        self.api.library = lambda year: {'id': 'other'}
        with self.assertRaisesRegex(SyncError, 'already exists'):
            synchronize(self.api, '2026', {}, True, self.registry)
        self.assertEqual(self.api.albums['1']['members'], {'a'})

    def test_album_membership_pagination(self):
        def call(method, endpoint, data):
            if data['page'] == 1:
                return {'assets': {'items': [{'id': 'a'}], 'nextPage': '2'}}
            return {'assets': {'items': [{'id': 'b'}], 'nextPage': None}}
        self.api.call = call
        self.assertEqual(_members(self.api, 'album'), {'a', 'b'})


if __name__ == '__main__': unittest.main()
