import tempfile
import unittest
from pathlib import Path

from app import album_metadata, albums, publish


class AlbumMetadataTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.media = self.root / "photo.jpg"
        self.media.write_bytes(b"disposable")
        self.version = albums.version(self.media, self.media.stat())
        self.appended = self.root / "photo.jpg.xmp"

    def test_new_sidecar_and_shared_legacy_metadata(self):
        album_metadata.update(self.media, self.version, {"favorite": True})
        self.assertEqual(albums.metadata(self.media), {"rating": 0, "favorite": True})
        companion = self.root / "photo.mp4"
        companion.touch()
        shared = self.root / "photo.xmp"
        self.appended.rename(shared)
        before = shared.read_bytes()
        for _ in range(2):
            album_metadata.update(self.media, self.version, {"rating": 5})
        self.assertEqual(albums.metadata(self.media), {"rating": 5, "favorite": True})
        self.assertEqual(albums.metadata(companion), {"rating": 0, "favorite": True})
        self.assertEqual(shared.read_bytes(), before)

    def test_malformed_sidecar_and_stale_media_version(self):
        self.appended.write_bytes(b"incomplete XML")
        with self.assertRaises(ValueError):
            album_metadata.update(self.media, self.version, {"rating": 5})
        self.assertEqual(self.appended.read_bytes(), b"incomplete XML")
        original = publish.sidecar(2, False)
        self.appended.write_bytes(original)
        self.media.write_bytes(b"replacement")
        with self.assertRaises(ValueError):
            album_metadata.update(self.media, self.version, {"favorite": True})
        self.assertEqual(self.appended.read_bytes(), original)
