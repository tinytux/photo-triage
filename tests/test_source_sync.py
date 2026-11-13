"""Managed imports: real files, fake Immich lifecycle, no private photo access."""
import copy
import datetime
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'lib'))
import source_sync as sync
import sync_coordinator as coordinator
import sync_metadata


def xmp(tags=(), rating=None):
    return ('<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
            '<rdf:RDF><rdf:Description' + (f' xmp:Rating="{rating}"' if rating is not None else '') + '>'
            '<dc:subject><rdf:Bag>' + ''.join(f'<rdf:li>{tag}</rdf:li>' for tag in tags) +
            '</rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>')


class FakeClient:
    def __init__(self, config, tool, year, readonly=False):
        self.worker = coordinator.Worker(config['working_root'], tool, year, readonly)
        self.worker.action = self.action
        self.events = Path(tool) / 'events'

    def action(self, function, *args):
        if function == 'stack_activity':
            return 'inactive'
        with self.events.open('a') as stream:
            stream.write(function + '\n')
        return ''

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def call(self, method, **kwargs):
        return self.worker.dispatch(dict(kwargs, method=method))

    def fetch(self, path, entry, store):
        store.cache_file(self.worker.store.root / path, entry)

    def upload(self, entry, store):
        self.worker.store.cache_file(store.blob_path(entry['sha256']), entry)


class SourceSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tool = self.root / 'tool'
        self.tool.mkdir()
        self.archive = self.root / 'archive'
        self.working = self.root / 'working'
        self.phone1 = self.root / 'phone one'
        self.phone2 = self.root / 'phone two'
        self.state = self.root / 'state'
        for path in (self.archive, self.working, self.phone1, self.phone2):
            path.mkdir()
        self.config = dict(version=1, archive_root=str(self.archive), working_root=str(self.working),
                           state_root=str(self.state), sources=[dict(id='user1', path=str(self.phone1)),
                           dict(id='user2', path=str(self.phone2))])
        real_scan = sync.scan_sources
        self.scanner = patch.object(coordinator, 'scan_sources', lambda *a, **kw: real_scan(*a, metadata_reader=lambda paths: {}, **kw))
        self.scanner.start()
        self.addCleanup(self.scanner.stop)
        quiet = patch.object(coordinator, 'say')
        quiet.start()
        self.addCleanup(quiet.stop)

    def put(self, root, name, contents='photo'):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    def app(self):
        return coordinator.Coordinator(copy.deepcopy(self.config), self.tool, FakeClient)

    def run_sync(self, kind='import', year='2026', **kwargs):
        return self.app().synchronize(year, kind, **kwargs)

    def test_source_hash_cache_reuses_unchanged_and_rehashes_changes(self):
        first = self.put(self.phone1, 'Camera/20260101_100000.jpg', 'first')
        cache = {}
        scan = lambda verify=False: sync.scan_sources(self.config['sources'], cache, {},
                                                       lambda paths: {}, verify_hashes=verify)
        with patch.object(sync, 'describe', wraps=sync.describe) as describe:
            scan()
            self.assertEqual(describe.call_count, 1)
            scan()
            self.assertEqual(describe.call_count, 1)
            second = self.put(self.phone1, 'Camera/20260102_100000.jpg', 'second')
            scan()
            self.assertEqual(describe.call_count, 2)
            first.write_text('changed')
            scan()
            self.assertEqual(describe.call_count, 3)
            scan(verify=True)
            self.assertEqual(describe.call_count, 5)
        self.assertEqual(cache['user1:Camera/20260101_100000.jpg']['entry']['sha256'],
                         sync.describe(first)['sha256'])
        self.assertEqual(cache['user1:Camera/20260102_100000.jpg']['entry']['sha256'],
                         sync.describe(second)['sha256'])

    def test_add_keeps_existing_files_and_trash_and_handles_hash_and_name_collisions(self):
        original = self.put(self.phone1, 'Camera/20260101_100000.jpg', 'existing')
        self.run_sync()
        before = self.working / '2026' / original.name
        trash_copy = self.put(self.working / '2026', '.deleted/20260103_100000.jpg', 'rejected')
        # Reconcile a preserved rejection first, as a real managed session does.
        self.run_sync()
        duplicate = self.put(self.phone2, 'Camera/20260104_100000.jpg', 'existing')
        collision = self.put(self.phone2, 'Camera/20260101_100000.jpg', 'different')
        new = self.put(self.phone1, 'Camera/20260105_100000.jpg', 'new')
        events = self.tool / 'events'
        events.write_text('')
        original_shell = FakeClient.action
        def active(client, function, *args):
            return 'active' if function == 'stack_activity' else original_shell(client, function, *args)
        with patch.object(FakeClient, 'action', active):
            with patch.object(sync, 'describe', wraps=sync.describe) as describe:
                self.app().add('2026')
                self.assertNotIn(before, [Path(c.args[0]) for c in describe.call_args_list])
        self.assertEqual(before.read_text(), 'existing')
        self.assertEqual(trash_copy.read_text(), 'rejected')
        self.assertFalse((self.working / '2026' / duplicate.name).exists())
        self.assertEqual((self.working / '2026' / new.name).read_text(), 'new')
        matches = list((self.working / '2026').glob('20260101_100000__*.jpg'))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].read_text(), collision.read_text())
        self.assertIn('cmd_rescan', events.read_text())
        self.assertNotIn('sync_prepare_year', events.read_text())
        self.assertFalse((self.state / '2026.add.pending.json').exists())
        self.run_sync('publish')
        self.assertTrue((self.archive / '2026' / new.name).exists())

    def test_add_interruption_resumes_without_overwriting(self):
        self.put(self.phone1, 'Camera/20260101_100000.jpg', 'baseline')
        self.run_sync()
        self.put(self.phone1, 'Camera/20260102_100000.jpg', 'one')
        self.put(self.phone1, 'Camera/20260103_100000.jpg', 'two')
        original_shell = FakeClient.action
        original_add = sync.LocalStore.add_blob
        count = [0]
        def active(client, function, *args):
            return 'active' if function == 'stack_activity' else original_shell(client, function, *args)
        def interrupted(store, path, entry):
            count[0] += 1
            if count[0] == 2:
                raise sync.SyncError('interrupted')
            return original_add(store, path, entry)
        with patch.object(FakeClient, 'action', active):
            with patch.object(sync.LocalStore, 'add_blob', interrupted):
                with self.assertRaisesRegex(sync.SyncError, 'interrupted'):
                    self.app().add('2026')
            self.assertTrue((self.state / '2026.add.pending.json').exists())
            with self.assertRaisesRegex(sync.SyncError, 'unfinished'):
                self.run_sync('publish')
            self.app().add('2026')
        self.assertFalse((self.state / '2026.add.pending.json').exists())
        self.assertEqual((self.working / '2026/20260102_100000.jpg').read_text(), 'one')
        self.assertEqual((self.working / '2026/20260103_100000.jpg').read_text(), 'two')

    def test_add_refuses_unindexed_working_media(self):
        self.put(self.phone1, 'Camera/20260101_100000.jpg', 'baseline')
        self.run_sync()
        self.put(self.working / '2026', 'unexpected.jpg', 'external')
        original_shell = FakeClient.action
        def active(client, function, *args):
            return 'active' if function == 'stack_activity' else original_shell(client, function, *args)
        with patch.object(FakeClient, 'action', active):
            with self.assertRaisesRegex(sync.SyncError, 'Unindexed working media'):
                self.app().add('2026')

    def test_add_dry_run_does_not_change_state_or_working_files(self):
        self.put(self.phone1, 'Camera/20260101_100000.jpg', 'baseline')
        self.run_sync()
        self.put(self.phone1, 'Camera/20260102_100000.jpg', 'new')
        state_before = (self.state / 'state.json').read_bytes()
        cache_before = (self.state / 'source-cache.json').read_bytes()
        working_before = sync.inventory(self.working / '2026')
        original_shell = FakeClient.action
        def active(client, function, *args):
            return 'active' if function == 'stack_activity' else original_shell(client, function, *args)
        with patch.object(FakeClient, 'action', active):
            self.app().add('2026', dry_run=True)
        self.assertEqual((self.state / 'state.json').read_bytes(), state_before)
        self.assertEqual((self.state / 'source-cache.json').read_bytes(), cache_before)
        self.assertEqual(sync.inventory(self.working / '2026'), working_before)
        self.assertFalse((self.state / '2026.add.pending.json').exists())

    def test_add_interruption_refuses_changed_destination(self):
        self.put(self.phone1, 'Camera/20260101_100000.jpg', 'baseline')
        self.run_sync()
        self.put(self.phone1, 'Camera/20260102_100000.jpg', 'addition')
        original_shell = FakeClient.action
        def active(client, function, *args):
            if function == 'stack_activity':
                return 'active'
            if function == 'cmd_rescan':
                raise sync.SyncError('rescan failed')
            return original_shell(client, function, *args)
        with patch.object(FakeClient, 'action', active):
            with self.assertRaisesRegex(sync.SyncError, 'rescan failed'):
                self.app().add('2026')
            destination = self.working / '2026/20260102_100000.jpg'
            destination.write_text('external change')
            with self.assertRaisesRegex(sync.SyncError, 'destination changed'):
                self.app().add('2026')
        self.assertEqual(destination.read_text(), 'external change')

    def test_two_sources_deduplicate_by_content_and_remember_both_origins(self):
        self.put(self.phone1, 'Camera/20260101_100000.jpg', 'same')
        self.put(self.phone2, 'Pictures/IMG-20260101-WA0001.jpg', 'same')
        before = sync.inventory(self.phone1), sync.inventory(self.phone2)
        self.run_sync()
        files = sync.inventory(self.working / '2026')
        self.assertEqual(list(files), ['20260101_100000.jpg'])
        state = sync.read_json(self.state / 'state.json')
        known = next(iter(state['known'].values()))
        self.assertEqual({o['source'] for o in known['origins']}, {'user1', 'user2'})
        self.assertEqual(before, (sync.inventory(self.phone1), sync.inventory(self.phone2)))
        self.assertFalse((self.archive / '2026').exists())
        self.run_sync('publish')
        self.assertEqual(sync.inventory(self.archive / '2026'), files)
        self.run_sync()
        self.assertEqual(len(sync.inventory(self.working / '2026')), 1)

    def test_same_name_different_content_preserves_both_and_pairs_share_suffix(self):
        self.put(self.phone1, 'Camera/20260202_120000.jpg', 'one')
        self.put(self.phone2, 'Camera/20260202_120000.jpg', 'two')
        self.put(self.phone2, 'Camera/20260202_120000.mov', 'motion')
        self.run_sync()
        files = list(sync.inventory(self.working / '2026'))
        self.assertEqual(len(files), 3)
        renamed = [Path(p).stem for p in files if '__' in p]
        self.assertEqual(len(renamed), 2)
        self.assertEqual(renamed[0], renamed[1])

    def test_collision_suffix_fits_long_unicode_filenames(self):
        name = '20260101_' + 'é' * 115 + '.jpg'
        self.put(self.phone1, name, 'one')
        self.put(self.phone2, name, 'two')
        self.run_sync()
        files = sync.inventory(self.working / '2026')
        self.assertEqual(len(files), 2)
        self.assertTrue(all(len(Path(path).name.encode()) <= 255 for path in files))

    def test_existing_archive_metadata_and_year_override_source_date(self):
        self.put(self.archive, '2025/renamed.jpg', 'same')
        self.put(self.archive, '2025/renamed.jpg.xmp', xmp(['Favorite', 'Holiday'], 4))
        self.put(self.phone1, 'Camera/20260101_100000.jpg', 'same')
        self.run_sync(year='2025')
        self.run_sync(year='2026')
        self.assertEqual((self.working / '2025/renamed.jpg.xmp').read_text(), xmp(['Favorite', 'Holiday'], 4))
        self.assertEqual(sync.inventory(self.working / '2026'), {})

    def test_rejection_and_later_other_phone_copy_do_not_reintroduce_photo(self):
        self.put(self.phone1, '20260101_100000.jpg', 'same')
        self.run_sync()
        self.run_sync('publish')
        rejected = self.working / '2026/.deleted/20260101_100000.jpg'
        rejected.parent.mkdir()
        (self.working / '2026/20260101_100000.jpg').rename(rejected)
        self.run_sync('publish')
        self.assertTrue((self.archive / '2026/.deleted/20260101_100000.jpg').exists())
        self.assertFalse((self.archive / '2026/20260101_100000.jpg').exists())
        self.put(self.phone2, 'WhatsApp/IMG-20260101-WA0123.jpg', 'same')
        self.run_sync()
        self.assertEqual(list(sync.inventory(self.working / '2026')), ['.deleted/20260101_100000.jpg'])
        (self.archive / '2026/.deleted/20260101_100000.jpg').unlink()
        self.run_sync()
        self.run_sync('publish')
        self.run_sync()
        self.assertEqual(sync.inventory(self.working / '2026'), {})
        self.assertTrue(next(iter(sync.read_json(self.state / 'state.json')['known'].values()))['rejected'])

    def test_missing_or_empty_working_year_does_not_reject_published_photos(self):
        self.put(self.phone1, '20260101_100000.jpg', 'kept')
        self.run_sync()
        self.run_sync('publish')
        archive_before = sync.inventory(self.archive / '2026')
        (self.working / '2026/20260101_100000.jpg').unlink()
        for dry_run in (True, False):
            for missing in (False, True):
                with self.subTest(dry_run=dry_run, missing=missing):
                    year_dir = self.working / '2026'
                    if missing:
                        year_dir.rmdir()
                    with self.assertRaisesRegex(sync.SyncError, 'missing or empty'):
                        self.run_sync('publish', dry_run=dry_run)
                    self.assertEqual(sync.inventory(self.archive / '2026'), archive_before)
                    self.assertFalse((self.state / '2026.pending.json').exists())
                    year_dir.mkdir(exist_ok=True)

        # Unrelated files must not make a missing collection look restored.
        self.put(self.working, '2026/.deleted/unrelated.jpg', 'unrelated')
        with self.assertRaisesRegex(sync.SyncError, 'missing or empty'):
            self.run_sync('publish')
        (self.working / '2026/.deleted/unrelated.jpg').unlink()

        # A restored working copy can be reconciled without changing the archive.
        self.put(self.working, '2026/20260101_100000.jpg', 'kept')
        self.run_sync('publish')
        self.assertEqual(sync.inventory(self.archive / '2026'), archive_before)

    def test_restored_working_copy_reconciles_without_reviving_rejected_photos(self):
        self.put(self.phone1, '20260101_100000.jpg', 'kept')
        self.put(self.phone1, '20260102_100000.jpg', 'rejected')
        self.run_sync()
        self.run_sync('publish')
        removed = self.working / '2026/.deleted/20260102_100000.jpg'
        removed.parent.mkdir()
        (self.working / '2026/20260102_100000.jpg').rename(removed)
        self.run_sync('publish')
        archive_before = sync.inventory(self.archive / '2026')
        shutil.rmtree(self.working / '2026')
        shutil.copytree(self.archive / '2026', self.working / '2026')
        self.run_sync()
        self.assertEqual(sync.inventory(self.working / '2026'), archive_before)
        self.assertEqual(sync.inventory(self.archive / '2026'), archive_before)
        self.assertFalse((self.working / '2026/20260102_100000.jpg').exists())

    def test_phone_removal_or_unavailable_source_never_deletes_archive(self):
        source = self.put(self.phone1, '20260101_100000.jpg')
        self.run_sync()
        self.run_sync('publish')
        source.unlink()
        self.phone2.rename(self.root / 'unavailable')
        self.run_sync()
        self.run_sync('publish')
        self.assertTrue((self.archive / '2026/20260101_100000.jpg').exists())

    def test_missing_published_root_does_not_reject_the_collection(self):
        self.put(self.archive, '2026/a.jpg')
        self.run_sync()
        self.run_sync('publish')
        self.archive.rename(self.root / 'unmounted')
        with self.assertRaisesRegex(sync.SyncError, 'archive root is unavailable'):
            self.run_sync()
        self.assertTrue((self.working / '2026/a.jpg').exists())

    def test_missing_entire_published_year_is_not_an_individual_deletion(self):
        self.put(self.archive, '2026/a.jpg')
        self.run_sync()
        self.run_sync('publish')
        (self.archive / '2026').rename(self.archive / 'missing-year')
        with self.assertRaisesRegex(sync.SyncError, 'year 2026 is unavailable'):
            self.run_sync()
        self.assertTrue((self.working / '2026/a.jpg').exists())

    def test_outside_deletion_rejects_retained_copy_and_sidecar(self):
        self.put(self.archive, '2026/a.jpg')
        self.put(self.archive, '2026/a.jpg.xmp', xmp(['Favorite'], 5))
        self.run_sync()
        self.run_sync('publish')
        (self.archive / '2026/a.jpg').unlink()
        self.run_sync()
        self.assertFalse((self.working / '2026/a.jpg').exists())
        self.assertTrue((self.working / '2026/.deleted/a.jpg.xmp').exists())
        self.run_sync('publish')
        self.assertEqual(set(sync.inventory(self.archive / '2026')), {'.deleted/a.jpg', '.deleted/a.jpg.xmp'})

    def test_outside_rename_is_not_rejection(self):
        self.put(self.archive, '2026/a.jpg')
        self.put(self.archive, '2026/a.jpg.xmp', xmp(['Favorite'], 5))
        self.run_sync()
        self.run_sync('publish')
        for suffix in ('', '.xmp'):
            (self.archive / ('2026/a.jpg' + suffix)).rename(self.archive / ('2026/b.jpg' + suffix))
        self.run_sync()
        self.assertEqual(set(sync.inventory(self.working / '2026')), {'b.jpg', 'b.jpg.xmp'})

    def test_outside_metadata_change_creates_refresh_including_favorite_removal(self):
        self.put(self.archive, '2026/a.jpg')
        self.put(self.archive, '2026/a.jpg.xmp', xmp(['Favorite', 'Old'], 5))
        self.run_sync()
        self.run_sync('publish')
        self.put(self.archive, '2026/a.jpg.xmp', xmp(['New'], 2))
        self.run_sync()
        refresh = sync.read_json(self.tool / 'snapshots/2026/.sync-refresh.json')
        self.assertEqual(refresh['a.jpg'], dict(tags=['New'], rating=2, favorite=False))

    def test_simultaneous_edits_conflict_then_explicit_choice_preserves_backup(self):
        self.put(self.archive, '2026/a.jpg')
        self.put(self.archive, '2026/a.jpg.xmp', xmp([], 1))
        self.run_sync()
        self.run_sync('publish')
        self.put(self.archive, '2026/a.jpg.xmp', xmp(['Local'], 2))
        self.put(self.working, '2026/a.jpg.xmp', xmp(['Remote'], 3))
        with self.assertRaises(sync.Conflict):
            self.run_sync()
        conflict = sync.read_json(self.state / '2026.conflicts.json')[0]
        self.app().resolve('2026', conflict['id'], 'archive')
        self.run_sync()
        self.assertEqual((self.working / '2026/a.jpg.xmp').read_text(), xmp(['Local'], 2))
        backups = list((self.tool / 'snapshots/2026/.sync-files/checkpoints').rglob('a.jpg.xmp'))
        self.assertIn(xmp(['Remote'], 3), [p.read_text() for p in backups])

    def test_initial_trial_conflict_can_be_resolved_with_stable_identity(self):
        self.put(self.archive, '2026/a.jpg', 'one')
        self.put(self.working, '2026/a.jpg', 'two')
        with self.assertRaises(sync.Conflict):
            self.run_sync()
        c = sync.read_json(self.state / '2026.conflicts.json')[0]
        self.app().resolve('2026', c['id'], 'working')
        self.run_sync()
        self.assertEqual((self.working / '2026/a.jpg').read_text(), 'two')
        self.run_sync('publish')
        self.assertEqual((self.archive / '2026/a.jpg').read_text(), 'two')

    def test_pause_pending_work_is_not_overwritten_by_later_archive_edits(self):
        self.put(self.archive, '2026/a.jpg')
        self.put(self.archive, '2026/a.jpg.xmp', xmp([], 1))
        self.run_sync()
        self.run_sync('publish')
        self.put(self.working, '2026/a.jpg.xmp', xmp(['Remote'], 2))
        self.run_sync()  # Resume without publication: preserve the dirty working state.
        self.put(self.archive, '2026/a.jpg.xmp', xmp(['Local'], 3))
        with self.assertRaises(sync.Conflict):
            self.run_sync()

    def test_dry_run_does_not_write_state_or_destinations(self):
        self.put(self.phone1, '20260101_100000.jpg')
        self.run_sync(dry_run=True)
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.tool.iterdir()), [])
        self.assertEqual(list(self.archive.iterdir()), [])
        self.assertEqual(list(self.working.iterdir()), [])

    def test_guide_preview_does_not_skip_import_on_next_action(self):
        self.put(self.phone1, '20260101_100000.jpg')
        app = self.app()
        app.synchronize('2026', 'import', dry_run=True)
        self.assertEqual(app.state['known'], {})
        app.synchronize('2026', 'import')
        self.assertTrue((self.working / '2026/20260101_100000.jpg').exists())

    def test_interrupted_publication_keeps_journal_and_does_not_cleanup(self):
        self.put(self.phone1, '20260101_100000.jpg')
        self.run_sync()
        real_apply = sync.LocalStore.apply
        def fail_archive(store, *args):
            if store.root == self.archive / '2026':
                raise OSError('simulated disk full')
            return real_apply(store, *args)
        with patch.object(sync.LocalStore, 'apply', fail_archive):
            with self.assertRaises(OSError):
                self.run_sync('publish', cleanup=True)
        self.assertTrue((self.state / '2026.pending.json').exists())
        self.assertNotIn('sync_commit_year', (self.tool / 'events').read_text())
        self.run_sync('publish')
        self.assertFalse((self.state / '2026.pending.json').exists())
        self.assertTrue((self.archive / '2026/20260101_100000.jpg').exists())
        self.assertIn('sync_commit_year', (self.tool / 'events').read_text())

    def test_preserved_mtime_content_edits_are_detected(self):
        path = self.put(self.archive, '2026/a.jpg', '1234')
        self.run_sync()
        self.run_sync('publish')
        st = path.stat()
        path.write_text('5678')
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.run_sync()
        self.assertEqual((self.working / '2026/a.jpg').read_text(), '5678')

    def test_files_never_share_source_inode_and_readonly_inputs_stay_readonly(self):
        path = self.put(self.phone1, '20260101_100000.jpg')
        path.chmod(0o444)
        self.run_sync()
        target = self.working / '2026/20260101_100000.jpg'
        self.assertNotEqual(path.stat().st_ino, target.stat().st_ino)
        self.assertTrue(target.stat().st_mode & 0o200)
        self.assertFalse(path.stat().st_mode & 0o200)

    def test_unusual_names_are_data_and_symlinks_are_rejected(self):
        self.put(self.archive, "2026/a'\n$(not-a-command).jpg")
        self.run_sync()
        self.assertTrue((self.working / "2026/a'\n$(not-a-command).jpg").exists())
        (self.archive / '2026/link.jpg').symlink_to(self.phone1 / 'elsewhere')
        with self.assertRaises(sync.SyncError):
            self.run_sync()

    def test_capture_date_filename_unknown_and_manual_assignment(self):
        self.put(self.phone1, '20260101_100000.jpg')
        self.put(self.phone1, 'unresolved.jpg', 'unknown')
        sources = self.config['sources']
        items, _, unknown = sync.scan_sources(sources, {}, {}, lambda paths: {str(paths[0]): '2024'})
        by_name = {i['relative']: i for i in items}
        self.assertEqual(by_name['20260101_100000.jpg']['year'], '2024')
        self.assertEqual(unknown, [dict(source='user1', path='unresolved.jpg')])
        assignments = {'user1:unresolved.jpg': dict(year='2023', sha256=by_name['unresolved.jpg']['entry']['sha256'])}
        items, _, unknown = sync.scan_sources(sources, {}, assignments, lambda paths: {})
        self.assertEqual(next(i['year'] for i in items if i['relative'] == 'unresolved.jpg'), '2023')
        self.assertEqual(unknown, [])
        self.assertIsNone(sync.filename_year('file_000020260101abcdef.jpg'))
        self.assertIsNone(sync.filename_year('20260230_120000.jpg'))
        self.assertIsNone(sync.filename_year('20260101abcd876325.jpg'))
        self.assertEqual(sync.filename_year('threema-20201121-143811-ba8267038b88af5b.jpg'), '2020')
        self.assertEqual(sync.filename_year('threema-20201211-181734-0769b4f98eee66d4.jpg'), '2020')
        self.assertEqual(sync.filename_year('threema-20250711-211417934.jpg'), '2025')
        self.assertEqual(sync.filename_year('image-20250831-121056-714.jpeg'), '2025')
        self.assertEqual(sync.filename_year('threema-20200506-185831-cdee422bd0862246.jpg'), '2020')
        self.assertEqual(sync.filename_year('image-20201612-112725.jpeg'), '2020')
        self.assertEqual(sync.filename_year('image-20202211-172210.jpeg'), '2020')
        self.assertEqual(sync.filename_year('image-20202902-123456.jpeg'), '2020')
        self.assertIsNone(sync.filename_year('image-20212902-123456.jpeg'))
        self.assertEqual(sync.filename_year('WhatsApp Image 2026-01-01 at 14.00.00.jpg'), '2026')

    def test_previously_cached_unresolved_filename_is_reclassified(self):
        name = 'Threema/image-20250831-121056-714.jpeg'
        path = self.put(self.phone1, name)
        key = 'user1:' + name
        cache = {key: dict(entry=sync.describe(path), fingerprint=sync.fingerprint(path.stat()), year=None)}
        def metadata(paths):
            self.assertEqual(paths, [])
            return {}
        items, _, unresolved = sync.scan_sources(self.config['sources'], cache, {}, metadata)
        self.assertEqual(next(item['year'] for item in items if item['key'] == key), '2025')
        self.assertEqual(unresolved, [])

    def test_recognized_unix_millisecond_filename_patterns(self):
        cases = {
            'Camera/2301510313010424.jpg': '2017',
            'Camera/2471515167229079.jpg': '2018',
            'Threema/1767525090608.gif': '2026',
            'Threema/1731334976316.gif': '2024',
            'Camera/VivaCut_video_1711824422138_HD.mp4': '2024',
        }
        for relative, year in cases.items():
            with self.subTest(relative=relative):
                self.assertEqual(sync.filename_year(Path(relative).name, relative, 'UTC'), year)
        for relative in ('Pictures/2301510313010424.jpg', 'Camera/2301510313010424.png',
                         'Signal/1767525090608.gif', 'Download/VivaCut_video_1711824422138_HD.mp4',
                         'Camera/1510313010424.jpg', 'Threema/1767525090608.jpg'):
            with self.subTest(relative=relative):
                self.assertIsNone(sync.filename_year(Path(relative).name, relative, 'UTC'))

    def test_timestamp_timezone_capture_priority_cache_and_manual_override(self):
        instant = datetime.datetime(2025, 12, 31, 23, 30, tzinfo=datetime.timezone.utc)
        stamp = int(instant.timestamp()) * 1000
        first = self.put(self.phone1, f'Threema/{stamp}.gif', 'first')
        second = self.put(self.phone1, f'Threema/{stamp + 1}.gif', 'second')
        self.assertEqual(sync.filename_year(first.name, first.relative_to(self.phone1).as_posix(), 'UTC'), '2025')
        self.assertEqual(sync.filename_year(first.name, first.relative_to(self.phone1).as_posix(), 'UTC'), '2026')
        cache = {}
        items, _, _ = sync.scan_sources(self.config['sources'], cache, {},
                                        lambda paths: {str(first): '2026'}, 'UTC')
        by_path = {i['relative']: i for i in items}
        a, b = first.relative_to(self.phone1).as_posix(), second.relative_to(self.phone1).as_posix()
        self.assertEqual(by_path[a]['year'], '2026')
        self.assertNotIn('timestamp_timezone', cache['user1:' + a])
        self.assertEqual(cache['user1:' + b]['timestamp_timezone'], 'UTC')
        items, _, _ = sync.scan_sources(self.config['sources'], cache, {}, lambda paths: {}, 'UTC')
        by_path = {i['relative']: i for i in items}
        self.assertEqual(by_path[a]['year'], '2026')  # Embedded capture year stays authoritative.
        self.assertEqual(by_path[b]['year'], '2025')
        assignment = {'user1:' + b: dict(year='2024', sha256=by_path[b]['entry']['sha256'])}
        items, _, _ = sync.scan_sources(self.config['sources'], cache, assignment, lambda paths: {}, 'UTC')
        self.assertEqual(next(i['year'] for i in items if i['relative'] == b), '2024')

    def test_unresolved_reclassifies_cached_timestamp(self):
        name = 'Camera/2301510313010424.jpg'
        path = self.put(self.phone2, name)
        key = 'user2:' + name
        cache = {key: dict(entry=sync.describe(path), fingerprint=sync.fingerprint(path.stat()), year=None)}
        items, _, unknown = sync.scan_sources(self.config['sources'], cache, {}, lambda paths: {})
        self.assertEqual(next(i['year'] for i in items if i['key'] == key), '2017')
        self.assertEqual(unknown, [])

    def test_timestamp_fallback_imports_each_file_into_its_year(self):
        gif = self.put(self.phone1, 'Threema/1767525090608.gif', 'animated image')
        photo = self.put(self.phone2, 'Camera/2301510313010424.jpg', 'older photo')
        before = (sync.describe(gif), sync.describe(photo))
        self.run_sync(year='2026')
        self.assertTrue((self.working / '2026/1767525090608.gif').exists())
        self.assertFalse((self.working / '2026/2301510313010424.jpg').exists())
        self.run_sync(year='2017')
        self.assertTrue((self.working / '2017/2301510313010424.jpg').exists())
        self.assertEqual(before, (sync.describe(gif), sync.describe(photo)))

    def test_invalid_timestamp_timezone_is_rejected(self):
        profile = self.root / 'profile.json'
        profile.write_text(json.dumps(dict(self.config, timestamp_timezone='Not/A_Timezone')))
        with self.assertRaisesRegex(sync.SyncError, 'valid IANA timezone'):
            coordinator.load_config(profile, self.tool)

    def test_changed_source_is_new_candidate_but_original_stays(self):
        source = self.put(self.phone1, '20260101_100000.jpg', 'one')
        self.run_sync()
        # Some filesystems have coarse or frozen timestamps; changing the size
        # guarantees this test exercises an invalidated fingerprint cache.
        source.write_text('two-new')
        self.run_sync()
        self.assertEqual(len(sync.inventory(self.working / '2026')), 2)

    def test_corrupt_or_changing_source_transfer_never_publishes_candidate(self):
        path = self.put(self.phone1, '20260101_100000.jpg', 'one')
        store = sync.LocalStore(self.archive / '2026', self.state / 'cache')
        old = sync.describe(path)
        path.write_text('two')
        with self.assertRaises(sync.SyncError):
            store.cache_file(path, old)
        self.assertFalse(store.blob_path(old['sha256']).exists())

    def test_duplicate_source_sidecars_conflict_without_overwriting_either(self):
        for phone, tag in ((self.phone1, 'One'), (self.phone2, 'Two')):
            self.put(phone, '20260101_100000.jpg', 'same')
            self.put(phone, '20260101_100000.jpg.xmp', xmp([tag], 3))
        with self.assertRaises(sync.Conflict):
            self.run_sync()
        self.assertEqual(sync.inventory(self.working / '2026'), {})
        self.assertEqual((self.phone1 / '20260101_100000.jpg.xmp').read_text(), xmp(['One'], 3))

    def test_invalid_xmp_is_detected_before_destination_writes(self):
        self.put(self.phone1, '20260101_100000.jpg')
        self.put(self.phone1, '20260101_100000.jpg.xmp', '<broken')
        with self.assertRaises(sync.SyncError):
            self.run_sync()
        self.assertEqual(sync.inventory(self.working / '2026'), {})
        self.assertFalse((self.state / '2026.pending.json').exists())

    def test_existing_duplicate_paths_are_preserved(self):
        for path in ('2026/a.jpg', '2026/holiday/b.jpg'):
            self.put(self.archive, path, 'identical')
        self.put(self.phone2, '20260101_100000.jpg', 'identical')
        self.run_sync()
        self.assertEqual(set(sync.inventory(self.working / '2026')), {'a.jpg', 'holiday/b.jpg'})

    def test_reusing_an_old_filename_after_rename_preserves_both_assets(self):
        self.put(self.archive, '2026/a.jpg', 'first')
        self.run_sync()
        self.run_sync('publish')
        (self.archive / '2026/a.jpg').rename(self.archive / '2026/b.jpg')
        self.run_sync()
        self.run_sync('publish')
        self.put(self.archive, '2026/a.jpg', 'second')
        self.run_sync()
        self.assertEqual((self.working / '2026/a.jpg').read_text(), 'second')
        self.assertEqual((self.working / '2026/b.jpg').read_text(), 'first')

    def test_guide_retry_does_not_remember_an_uncommitted_import(self):
        self.put(self.phone1, '20260101_100000.jpg')
        sidecar = self.put(self.phone1, '20260101_100000.jpg.xmp', '<broken')
        app = self.app()
        with self.assertRaises(sync.SyncError):
            app.synchronize('2026', 'import')
        self.assertEqual(app.state['known'], {})
        sidecar.write_text(xmp(['Fixed'], 2))
        app.synchronize('2026', 'import')
        self.assertTrue((self.working / '2026/20260101_100000.jpg').exists())

    def test_finish_resumes_interrupted_import_then_publishes(self):
        self.put(self.phone1, '20260101_100000.jpg')
        with patch.object(sync.LocalStore, 'apply', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.run_sync()
        self.run_sync('publish')
        self.assertTrue((self.archive / '2026/20260101_100000.jpg').exists())
        self.assertTrue(sync.read_json(self.state / 'state.json')['years']['2026']['finished'])

    def test_sidecar_removal_clears_metadata_in_retained_database(self):
        self.put(self.archive, '2026/a.jpg')
        self.put(self.archive, '2026/a.jpg.xmp', xmp(['Favorite'], 4))
        self.run_sync()
        self.run_sync('publish')
        (self.archive / '2026/a.jpg.xmp').unlink()
        self.run_sync()
        refresh = sync.read_json(self.tool / 'snapshots/2026/.sync-refresh.json')
        self.assertEqual(refresh['a.jpg'], dict(tags=[], rating=None, favorite=False))

    def test_explicit_restore_updates_identity_and_later_companion_location(self):
        self.put(self.phone1, '20260101_100000.jpg', 'same')
        self.put(self.archive, '2026/.deleted/holiday/a.jpg', 'same')
        self.run_sync()
        self.run_sync('publish')
        restored = self.archive / '2026/holiday/a.jpg'
        restored.parent.mkdir(parents=True)
        (self.archive / '2026/.deleted/holiday/a.jpg').rename(restored)
        self.run_sync()
        state = sync.read_json(self.state / 'state.json')
        known = state['known'][sync.describe(restored)['sha256']]
        self.assertFalse(known['rejected'])
        self.assertEqual(known['path'], 'holiday/a.jpg')
        self.put(self.phone1, '20260101_100000.mov', 'motion')
        self.run_sync()
        self.assertTrue((self.working / '2026/holiday/a.mov').exists())

    def test_store_resumes_partial_application_and_rejects_external_change(self):
        store = sync.LocalStore(self.archive / '2026', self.state / 'local')
        old = self.put(store.root, 'a.jpg', 'before')
        before = store.inventory()
        source = self.put(self.phone1, 'new.jpg', 'after')
        entry = sync.describe(source)
        store.cache_file(source, entry)
        after = {'a.jpg': entry, 'b.jpg': entry}
        copy_blob = store.copy_blob
        def fail_second(path, value):
            if path == 'b.jpg':
                raise OSError('interrupted')
            copy_blob(path, value)
        transaction = 'a' * 32
        with patch.object(store, 'copy_blob', fail_second):
            with self.assertRaises(OSError):
                store.apply(transaction, before, after)
        self.assertEqual(old.read_text(), 'after')
        self.assertFalse((store.root / 'b.jpg').exists())
        # Simulate a torn final progress receipt.
        with (store.state / 'transactions' / (transaction + '.progress')).open('ab') as stream:
            stream.write(b'"torn')
        store.apply(transaction, before, after)
        self.assertEqual((store.root / 'b.jpg').read_text(), 'after')
        self.assertEqual((store.state / 'checkpoints' / transaction / 'a.jpg').read_text(), 'before')
        old.write_text('outside edit')
        with self.assertRaises(sync.SyncError):
            store.apply(transaction, before, after)
        self.assertEqual(old.read_text(), 'outside edit')

    def test_cached_blob_does_not_hide_source_change(self):
        source = self.put(self.phone1, 'image.jpg', 'before')
        entry = sync.describe(source)
        store = sync.LocalStore(self.archive / '2026', self.state / 'cache')
        store.cache_file(source, entry)
        source.write_text('after')
        with self.assertRaises(sync.SyncError):
            store.cache_file(source, entry)

    def test_real_worker_protocol_transfers_bytes_and_holds_year_lock(self):
        shutil.copytree(PROJECT / 'lib', self.tool / 'lib', ignore=shutil.ignore_patterns('*.sh', '__pycache__', '*.pyc'))
        import fcntl
        with coordinator.Client(self.config, self.tool, '2026') as client:
            self.assertEqual(client.call('inventory'), {})
            lock = self.tool / 'snapshots/2026/.workflow.lock'
            with lock.open('a') as stream:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            store = sync.LocalStore(self.archive / '2026', self.state / 'cache')
            source = self.put(self.phone1, 'image.jpg', 'binary\x00\n{"method":"evil"}\n')
            entry = sync.describe(source)
            store.cache_file(source, entry)
            self.assertEqual(client.call('missing', digests=[entry['sha256']]), [entry['sha256']])
            client.upload(entry, store)
            self.assertEqual(client.call('missing', digests=[entry['sha256']]), [])
            client.upload(entry, store)  # A cached upload still consumes its frame.
            transaction = 'b' * 32
            client.call('begin', transaction=transaction)
            client.call('apply', transaction=transaction, before={}, after={'image.jpg': entry})
            self.assertEqual(client.call('inventory')['image.jpg']['sha256'], entry['sha256'])
            receive = sync.LocalStore(self.archive / '2026', self.state / 'receive')
            client.fetch('image.jpg', entry, receive)
            self.assertEqual(receive.blob_path(entry['sha256']).read_bytes(), source.read_bytes())
            client.call('end', transaction=transaction)

    def test_worker_rejects_mutation_in_readonly_mode(self):
        shutil.copytree(PROJECT / 'lib', self.tool / 'lib', ignore=shutil.ignore_patterns('*.sh', '__pycache__', '*.pyc'))
        with coordinator.Client(self.config, self.tool, '2026', readonly=True) as client:
            self.assertEqual(client.call('inventory'), {})
            with self.assertRaises(sync.SyncError):
                client.call('begin', transaction='b' * 32)
        self.assertEqual([path.name for path in self.tool.iterdir()], ['lib'])

    def test_configuration_rejects_root_overlap_and_source_symlinks(self):
        profile = self.root / 'profile.json'
        for change in ({'archive_root': str(self.phone1 / 'inside')}, {'state_root': str(self.archive)}):
            profile.write_text(json.dumps(dict(self.config, **change)))
            with self.assertRaises(sync.SyncError):
                coordinator.load_config(profile, self.tool)
        alias = self.root / 'alias'
        alias.symlink_to(self.phone1, target_is_directory=True)
        config = copy.deepcopy(self.config)
        config['sources'][0]['path'] = str(alias)
        profile.write_text(json.dumps(config))
        with self.assertRaises(sync.SyncError):
            coordinator.load_config(profile, self.tool)

    def test_cli_rejects_removed_direct_mutating_command(self):
        result = subprocess.run([sys.executable, '-B', str(PROJECT / 'photo-triage'),
                                 'assign-year', '2026', '--dry-run'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.state.exists())

    def test_unresolved_report_is_read_only_and_filters_recognized_dates(self):
        import fcntl
        profile = self.root / 'profile.json'
        profile.write_text(json.dumps(self.config))
        self.state.mkdir()
        digest = 'a' * 64
        cache = {
            'user1:Pictures/undated.jpg': {'year': None, 'entry': {'sha256': digest}},
            'user1:Threema/image-20201612-112725.jpeg': {'year': None, 'entry': {'sha256': 'b' * 64}},
            'user2:already-known.jpg': {'year': None, 'entry': {'sha256': 'c' * 64}},
            'user2:assigned.jpg': {'year': None, 'entry': {'sha256': 'd' * 64}},
            'user2:Camera/2301510313010424.jpg': {'year': None, 'entry': {'sha256': 'e' * 64}},
            'user1:Threema/1767525090608.gif': {'year': None, 'entry': {'sha256': 'f' * 64}},
            'user2:Camera/VivaCut_video_1711824422138_HD.mp4': {'year': None, 'entry': {'sha256': '9' * 64}},
        }
        sync.atomic_json(self.state / 'source-cache.json', cache)
        sync.atomic_json(self.state / 'state.json', {
            'version': 1, 'known': {'c' * 64: {'year': '2024'}}, 'years': {}, 'sources': {},
            'assignments': {'user2:assigned.jpg': {'year': '2025', 'sha256': 'd' * 64}}})
        import contextlib
        stdout, stderr = io.StringIO(), io.StringIO()
        before = (self.state / 'state.json').read_bytes(), (self.state / 'source-cache.json').read_bytes()
        with (self.state / '.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.app().unresolved()
        self.assertEqual([json.loads(line) for line in stdout.getvalue().splitlines()],
                         [{'source': 'user1', 'path': 'Pictures/undated.jpg'}])
        self.assertEqual(before, ((self.state / 'state.json').read_bytes(),
                                  (self.state / 'source-cache.json').read_bytes()))


class MetadataTests(unittest.TestCase):
    def test_asset_search_fetches_hidden_live_photo_companion(self):
        api = object.__new__(sync_metadata.Immich)
        def call(method, endpoint, data=None):
            if endpoint == 'libraries': return [dict(id='library', importPaths=['/import/2026'])]
            if endpoint == 'search/metadata':
                return dict(assets=dict(nextPage=None, items=[dict(id='photo', libraryId='library',
                    originalPath='/import/2026/a.jpg', livePhotoVideoId='video')]))
            self.assertEqual(endpoint, 'assets/video')
            return dict(id='video', libraryId='library', originalPath='/import/2026/a.mov')
        api.call = call
        self.assertEqual(set(api.assets('2026')), {'/import/2026/a.jpg', '/import/2026/a.mov'})

    def test_fresh_import_uses_native_scan_without_refreshing_every_original_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'refresh.json'
            sync.atomic_json(file, {'a.jpg': {}})
            class API:
                def wait(self): pass
                def assets(self, year): return {'/import/2026/a.jpg': dict(id='new', isTrashed=False)}
                def call(self, *args): raise AssertionError('New untagged media was already imported by the scan')
            sync_metadata.refresh('2026', file, API(), initialized=set())
            self.assertEqual(sync.read_json(file), {})

    def test_refresh_removes_old_tags_rating_and_favorite(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'refresh.json'
            sync.atomic_json(file, {'a.jpg': dict(tags=['New'], rating=None, favorite=False)})
            class API:
                calls = []
                def wait(self): pass
                def assets(self, year): return {'/import/2026/a.jpg': dict(id='asset', isTrashed=True)}
                def call(self, method, endpoint, data=None):
                    self.calls.append((method, endpoint, data))
                    if method == 'GET': return dict(tags=[dict(id='old', value='Favorite')])
                    if endpoint == 'tags': return [dict(id='new', value='New')]
                    if endpoint.startswith('tags/'): return [dict(id='asset', success=True)]
            api = API()
            sync_metadata.refresh('2026', file, api)
            self.assertIn(('DELETE', 'tags/old/assets', {'ids': ['asset']}), api.calls)
            self.assertIn(('PUT', 'assets/asset', dict(rating=None, isFavorite=False)), api.calls)
            self.assertIn(('POST', 'trash/restore/assets', {'ids': ['asset']}), api.calls)
            self.assertEqual(sync.read_json(file), {})

    def test_failed_refresh_retains_desired_values(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'refresh.json'
            desired = {'a.jpg': dict(tags=[], rating=None, favorite=False)}
            sync.atomic_json(file, desired)
            class API:
                def wait(self): raise sync.SyncError('failed queue')
            with self.assertRaises(sync.SyncError):
                sync_metadata.refresh('2026', file, API())
            self.assertEqual(sync.read_json(file), desired)


if __name__ == '__main__':
    unittest.main()
