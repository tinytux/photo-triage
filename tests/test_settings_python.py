"""TOML settings tests never read the user's private configuration."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from settings import load_settings
from source_sync import SyncError


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_defaults_and_environment(self):
        settings = load_settings(self.root, {'PHOTO_TRIAGE_ADMIN_PASSWORD': 'secret'})
        self.assertEqual(settings.admin_password, 'secret')
        self.assertNotIn('secret', repr(settings))
        self.assertEqual(settings.bind_address, '127.0.0.1')
        self.assertEqual(settings.favorite_sync_timeout, 1800)

    def test_toml_overrides_environment_and_resolves_relative_paths(self):
        (self.root / '.photo-triage.toml').write_text(
            'sync_config = ".photo-triage-sync.json"\nexiftool = ".local-tools/exiftool/exiftool"\n'
            'admin_password = "local-secret"\nfavorite_sync_timeout = 30\n')
        settings = load_settings(self.root, {'PHOTO_TRIAGE_ADMIN_PASSWORD': 'environment-secret'})
        self.assertEqual(settings.sync_config, self.root / '.photo-triage-sync.json')
        self.assertEqual(settings.exiftool, str(self.root / '.local-tools/exiftool/exiftool'))
        self.assertEqual(settings.admin_password, 'local-secret')
        self.assertEqual(settings.favorite_sync_timeout, 30)

    def test_invalid_settings_fail_closed(self):
        for text in ('unknown = 1\n', 'favorite_sync_timeout = 0\n', 'admin_email = [1]\n', 'bad = [\n'):
            with self.subTest(text=text):
                (self.root / '.photo-triage.toml').write_text(text)
                with self.assertRaises(SyncError):
                    load_settings(self.root, {})


if __name__ == '__main__':
    unittest.main()
