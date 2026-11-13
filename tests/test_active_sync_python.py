"""Non-destructive active-review sync planning with disposable inventories."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from active_sync import baseline_from_entities, plan_active_sync
from source_sync import SyncError


def item(digest):
    return {'sha256': digest}


class ActiveSyncTests(unittest.TestCase):
    def test_trash_is_published_without_removing_worker_original_and_can_be_restored(self):
        archive = {'a.jpg': item('original')}
        worker = {'a.jpg': item('original')}
        previous = {'a.jpg': {'worker_sha256': 'original', 'archive_paths': {'a.jpg': 'original'}}}
        plan = plan_active_sync(archive, worker, previous, {'a.jpg': 'move'})
        self.assertEqual([(w.destination, w.worker_source) for w in plan.archive_writes], [('.deleted/a.jpg', 'a.jpg')])
        self.assertEqual(plan.archive_removals, ('a.jpg',))
        self.assertEqual(plan.worker_uploads, ())
        restored = plan_active_sync({'.deleted/a.jpg': item('original')}, worker, plan.baseline, {})
        self.assertEqual([(w.destination, w.worker_source) for w in restored.archive_writes], [('a.jpg', 'a.jpg')])
        self.assertEqual(restored.archive_removals, ('.deleted/a.jpg',))

    def test_shared_companion_is_copied_and_kept_in_both_locations(self):
        archive = {'a.xmp': item('metadata')}
        worker = {'a.xmp': item('metadata')}
        previous = {'a.xmp': {'worker_sha256': 'metadata', 'archive_paths': {'a.xmp': 'metadata'}}}
        plan = plan_active_sync(archive, worker, previous, {'a.xmp': 'copy'})
        self.assertEqual([w.destination for w in plan.archive_writes], ['.deleted/a.xmp'])
        self.assertEqual(plan.archive_removals, ())
        self.assertEqual(set(plan.baseline['a.xmp']['archive_paths']), {'a.xmp', '.deleted/a.xmp'})

    def test_new_laptop_file_is_uploaded_and_worker_edits_are_published(self):
        archive = {'a.xmp': item('old'), 'new.jpg': item('new')}
        worker = {'a.xmp': item('rating')}
        previous = {'a.xmp': {'worker_sha256': 'old', 'archive_paths': {'a.xmp': 'old'}}}
        plan = plan_active_sync(archive, worker, previous, {})
        self.assertEqual([(w.destination, w.sha256) for w in plan.archive_writes], [('a.xmp', 'rating')])
        self.assertEqual([(w.destination, w.sha256) for w in plan.worker_uploads], [('new.jpg', 'new')])

    def test_unpublished_media_and_new_sidecar_are_published(self):
        worker = {'a.jpg': item('photo'), 'a.jpg.xmp': item('rating')}
        previous = {'a.jpg': {'worker_sha256': 'photo', 'archive_paths': {}}}
        plan = plan_active_sync({}, worker, previous, {'a.jpg': 'move', 'a.jpg.xmp': 'move'})
        self.assertEqual({w.destination for w in plan.archive_writes},
                         {'.deleted/a.jpg', '.deleted/a.jpg.xmp'})
        self.assertEqual(plan.archive_removals, ())

    def test_baseline_from_existing_state_handles_unpublished_imports(self):
        known = {'path': 'a.jpg', 'media': True, 'files': {'original': item('a'), 'append': item('x')}}
        unpublished = {'path': 'b.jpg', 'media': True, 'files': {'original': item('b')}}
        result = baseline_from_entities({'a': {'a': known, 'w': known}, 'b': {'a': None, 'w': unpublished}})
        self.assertEqual(result['a.jpg.xmp']['archive_paths'], {'a.jpg.xmp': 'x'})
        self.assertEqual(result['b.jpg']['archive_paths'], {})

    def test_conflicting_missing_and_untracked_files_fail_closed(self):
        baseline = {'a.jpg': {'worker_sha256': 'old', 'archive_paths': {'a.jpg': 'old'}}}
        with self.assertRaises(SyncError):
            plan_active_sync({'a.jpg': item('laptop-edit')}, {'a.jpg': item('remote-edit')}, baseline, {})
        with self.assertRaises(SyncError):
            plan_active_sync({'a.jpg': item('old')}, {}, baseline, {})
        with self.assertRaises(SyncError):
            plan_active_sync({}, {'unknown.jpg': item('unknown')}, {}, {})
        with self.assertRaises(SyncError):
            plan_active_sync({'a.jpg': item('old')}, {'a.jpg': item('old')}, baseline, {'../outside': 'move'})


if __name__ == '__main__':
    unittest.main()
