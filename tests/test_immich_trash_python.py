"""Immich Trash collection uses fake API data and disposable media."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from immich_trash import collect_trash
from source_sync import SyncError


def asset(identity, path, trashed, link=None):
    return {'id': identity, 'libraryId': 'library', 'originalPath': '/import/2026/' + path,
            'isTrashed': trashed, 'livePhotoVideoId': link}


class FakeAPI:
    token = 'token'
    def __init__(self, assets, linked=None):
        self.items, self.linked = assets, linked or {}
    def library(self, year): return {'id': 'library'}
    def call(self, method, endpoint, data=None):
        if endpoint == 'search/metadata': return {'assets': {'items': self.items, 'nextPage': None}}
        if endpoint.startswith('assets/'): return self.linked[endpoint.split('/')[-1]]
        raise AssertionError(endpoint)


class TrashInventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def put(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'photo')

    def test_trashed_photo_and_sidecar_are_selected_without_mutation(self):
        self.put('a.jpg'); self.put('a.jpg.xmp')
        plan = collect_trash(FakeAPI([asset('a', 'a.jpg', True)]), '2026', self.root)
        self.assertEqual({entry['source'] for entry in plan['entries']}, {'a.jpg', 'a.jpg.xmp'})
        self.assertTrue(all(entry['action'] == 'move' for entry in plan['entries']))
        self.assertTrue((self.root / 'a.jpg').exists())

    def test_shared_live_photo_and_shared_sidecar_are_copied(self):
        for name in ('a.jpg', 'a.mov', 'a.xmp', 'kept.jpg'): self.put(name)
        selected = asset('photo', 'a.jpg', True, 'video-id')
        kept = asset('kept', 'kept.jpg', False, 'video-id')
        video = asset('video-id', 'a.mov', False)
        plan = collect_trash(FakeAPI([selected, kept], {'video-id': video}), '2026', self.root)
        actions = {entry['source']: entry['action'] for entry in plan['entries']}
        self.assertEqual(actions, {'a.jpg': 'move', 'a.mov': 'copy', 'a.xmp': 'copy'})

    def test_missing_or_cross_library_data_fails_closed(self):
        with self.assertRaises(SyncError):
            collect_trash(FakeAPI([asset('a', 'missing.jpg', True)]), '2026', self.root)
        wrong = asset('a', 'a.jpg', True)
        wrong['libraryId'] = 'another'
        with self.assertRaises(SyncError):
            collect_trash(FakeAPI([wrong]), '2026', self.root)


if __name__ == '__main__':
    unittest.main()
