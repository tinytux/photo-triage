"""Trash preservation uses real temporary files and a stateful Immich API mock."""

import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import time
import unittest

import test_regressions as fixtures
import test_workflow as workflow


MOCK_API = r'''
import json
from pathlib import Path
import sys

args = sys.argv[1:]
method = args[args.index('-X') + 1] if '-X' in args else 'GET'
endpoint = next(a for a in args if a.startswith('http://')).split('/api/')[1]
flag = '--data-binary' if '--data-binary' in args else '-d'
body = json.loads(args[args.index(flag) + 1]) if flag in args else None
file = Path('trash-api.json')
state = json.loads(file.read_text())
with Path('trash-requests.jsonl').open('a') as log:
    log.write(json.dumps([method, endpoint, body]) + '\n')
if state.get('fail') == endpoint:
    sys.exit(22)
if endpoint == 'admin/config':
    if method == 'PUT' and not state.get('ignore_updates'):
        state['config'] = body
    result = state['config']
elif endpoint == 'libraries':
    if method == 'POST':
        state['library'] = dict(id='library', importPaths=[], exclusionPatterns=[])
        result = state['library']
    else:
        result = [state['library']] if state.get('library') else []
elif endpoint == 'libraries/library':
    if method == 'PUT' and not state.get('ignore_updates'):
        state['library'].update(body)
    result = state['library']
elif endpoint == 'libraries/library/scan':
    result = {}
elif endpoint == 'search/metadata':
    assert body['libraryId'] == 'library' and body['withDeleted'] and body['withStacked']
    assets = [a for a in state['assets'] if a['libraryId'] == body['libraryId']]
    start = (body['page'] - 1) * 2
    items = assets[start:start + 2]
    next_page = str(body['page'] + 1) if start + 2 < len(assets) else None
    if state.get('bad_pagination'):
        next_page = str(body['page'])
    if state.get('cross_library'):
        items = [dict(state['assets'][0], libraryId='other')]
    result = dict(assets=dict(items=items, nextPage=next_page))
elif endpoint.startswith('assets/'):
    result = next(a for a in state.get('hidden', []) if a['id'] == endpoint.split('/')[1])
else:
    raise AssertionError((method, endpoint, body))
file.write_text(json.dumps(state))
print(json.dumps(result))
'''


class TrashTests(unittest.TestCase):
    setUp = fixtures.RegressionTests.setUp
    bash = fixtures.RegressionTests.bash

    def asset(self, name, trashed=True, **values):
        return dict(id=name, libraryId='library', originalPath='/import/2023/' + name,
                    isTrashed=trashed, livePhotoVideoId=None, **values)

    def setup_api(self, assets, **options):
        state = dict(
            assets=assets, library=dict(id='library', importPaths=['/import/2023'],
                                       exclusionPatterns=['**/private/**']),
            config=dict(trash=dict(enabled=False, days=30), other=dict(preserved=True)),
            **options,
        )
        (self.root / 'trash-api.json').write_text(json.dumps(state))
        (self.root / 'trash_api.py').write_text(MOCK_API)
        return '''
login_token() { echo token; }
find_library() { echo library; }
curl() { python3 "$PWD/trash_api.py" "$@"; }
'''

    def finish_setup(self, assets, **options):
        return '''
actual_collect=$(declare -f collect_trash_plan)
''' + workflow.WorkflowTests.prepare_stack(self) + '''
eval "$actual_collect"
''' + self.setup_api(assets, **options)

    def make_file(self, name, content='photo'):
        path = self.live / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def requests(self):
        return [json.loads(line) for line in (self.root / 'trash-requests.jsonl').read_text().splitlines()]

    def manifests(self):
        return list((self.tool / 'snapshots/2023/.trash-moves').glob('*.json'))

    def test_normal_trash_finish_preserves_original_sidecar_and_active_files(self):
        self.make_file('holiday/photo.jpg', 'rejected photo')
        self.make_file('holiday/photo.jpg.xmp', 'metadata')
        result = self.bash(self.finish_setup([
            self.asset('holiday/photo.jpg'), self.asset('keep.jpg', False),
        ]) + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
cmd_finish 2023 --yes --cleanup
[[ ! -d "$STACKS_DIR/2023" ]]
''')
        self.assertEqual((self.live / '.deleted/holiday/photo.jpg').read_text(), 'rejected photo')
        self.assertEqual((self.live / '.deleted/holiday/photo.jpg.xmp').read_text(), 'metadata')
        self.assertFalse((self.live / 'holiday/photo.jpg').exists())
        self.assertTrue((self.live / 'keep.jpg').exists())
        manifest = json.loads(self.manifests()[0].read_text())
        self.assertTrue(manifest['complete'])
        self.assertTrue(all(e['done'] for e in manifest['entries']))
        self.assertIn('listed separately', result.stdout)
        self.assertTrue((Path(manifest['checkpoint']) / 'holiday/photo.jpg').exists())

    def test_restore_in_immich_before_finish_and_pause_leave_originals(self):
        self.make_file('restored.jpg')
        self.bash(self.finish_setup([self.asset('restored.jpg', False)]) + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
cmd_stop 2023
[[ -f archive/2023/restored.jpg && ! -e archive/2023/.deleted ]]
cmd_finish 2023 --yes
[[ -f archive/2023/restored.jpg && ! -e archive/2023/.deleted ]]
''')
        self.assertEqual(self.manifests(), [])

    def test_pagination_and_library_isolation(self):
        assets = [self.asset(f'{i}.jpg', i % 2 == 0) for i in range(5)]
        assets.append(dict(self.asset('other.jpg'), libraryId='other'))
        for a in assets:
            self.make_file(a['id'])
        self.bash(self.setup_api(assets) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
''')
        self.assertEqual(len([r for r in self.requests() if r[1] == 'search/metadata']), 3)
        self.assertTrue((self.live / 'other.jpg').exists())
        self.assertEqual({p.name for p in (self.live / '.deleted').iterdir()}, {'0.jpg', '2.jpg', '4.jpg'})

    def test_linked_hidden_live_photo_and_shared_sidecar(self):
        photo = self.asset('shot.jpg')
        photo['livePhotoVideoId'] = 'motion'
        video = dict(self.asset('shot.mov', False), id='motion')
        for name in ['shot.jpg', 'shot.mov', 'shot.xmp', 'shot.raw']:
            self.make_file(name, name)
        self.bash(self.setup_api([photo, self.asset('shot.raw', False)], hidden=[video]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
''')
        self.assertTrue((self.live / '.deleted/shot.jpg').exists())
        self.assertTrue((self.live / '.deleted/shot.mov').exists())
        self.assertFalse((self.live / 'shot.mov').exists())
        self.assertTrue((self.live / 'shot.raw').exists())
        sidecar = self.live / 'shot.xmp'
        archived = self.live / '.deleted/shot.xmp'
        self.assertEqual(sidecar.read_text(), archived.read_text())
        self.assertNotEqual(sidecar.stat().st_ino, archived.stat().st_ino)

    def test_embedded_motion_clip_stays_in_disposable_storage(self):
        photo = self.asset('keep.jpg')
        photo['livePhotoVideoId'] = 'motion'
        video = dict(self.asset('motion', False), originalPath='/data/encoded-video/motion.mp4',
                     type='VIDEO', visibility='hidden')
        self.bash(self.setup_api([photo], hidden=[video]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
[[ -f archive/2023/.deleted/keep.jpg ]]
''')

    def test_shared_motion_video_retains_its_original_copy(self):
        first = self.asset('first.jpg')
        kept = self.asset('kept.jpg', False)
        first['livePhotoVideoId'] = kept['livePhotoVideoId'] = 'motion'
        video = dict(self.asset('motion.mov', False), id='motion')
        for name in ['first.jpg', 'kept.jpg', 'motion.mov']:
            self.make_file(name)
        self.bash(self.setup_api([first, kept, video]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
[[ -f archive/2023/motion.mov && -f archive/2023/.deleted/motion.mov ]]
[[ -f archive/2023/kept.jpg && ! -f archive/2023/first.jpg ]]
''')

    def test_unusual_filenames_and_both_sidecar_conventions(self):
        name = "nested\n/name $'\" \\#012\t.jpg\n"
        self.make_file(name)
        self.make_file(name + '.xmp', 'sidecar')
        self.make_file(name.rsplit('.', 1)[0] + '.xmp', 'alternate sidecar')
        self.bash(self.setup_api([dict(self.asset('id'), originalPath='/import/2023/' + name)]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
''')
        self.assertEqual((self.live / '.deleted' / name).read_text(), 'photo')
        self.assertEqual((self.live / '.deleted' / (name + '.xmp')).read_text(), 'sidecar')

    def test_collision_is_detected_before_any_moves(self):
        for name in ['a.jpg', 'z.jpg', '.deleted/z.jpg']:
            self.make_file(name, name)
        result = self.bash(self.setup_api([self.asset('a.jpg'), self.asset('z.jpg')]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
''', success=False)
        self.assertIn('collision', result.stderr)
        self.assertTrue((self.live / 'a.jpg').exists())
        self.assertEqual((self.live / '.deleted/z.jpg').read_text(), '.deleted/z.jpg')
        self.assertEqual(self.manifests(), [])

    def test_unsafe_paths_and_symlinks_are_refused(self):
        for path in ['/import/2024/keep.jpg', '/import/2023/../keep.jpg',
                     '/import/2023/.deleted/keep.jpg', '/import/2023/link.jpg']:
            with self.subTest(path=path):
                link = self.live / 'link.jpg'
                if not link.is_symlink():
                    link.symlink_to(self.live / 'keep.jpg')
                self.bash(self.setup_api([dict(self.asset('id'), originalPath=path)]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
''', success=False)
        (self.live / '.deleted').symlink_to(self.root)
        self.bash(self.setup_api([self.asset('keep.jpg')]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
''', success=False)
        self.assertTrue((self.live / 'keep.jpg').exists())

    def test_api_failures_and_invalid_pagination_prevent_cleanup(self):
        for options in [dict(fail='search/metadata'), dict(bad_pagination=True), dict(cross_library=True)]:
            with self.subTest(options=options):
                self.bash(self.finish_setup([self.asset('keep.jpg')], **options) + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
if cmd_finish 2023 --yes --cleanup; then exit 99; fi
[[ -f "$STACKS_DIR/2023/.env" ]]
[[ $(stack_activity 2023) == inactive ]]
jq -e '.finished == false' "$(workflow_file 2023)" >/dev/null
''')
                self.assertTrue((self.live / 'keep.jpg').exists())

    def test_partial_failure_can_resume_without_starting_immich(self):
        for name in ['a.jpg', 'b.jpg']:
            self.make_file(name, name)
        setup = self.finish_setup([self.asset('a.jpg'), self.asset('b.jpg')])
        self.bash(setup + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
cp() { if [[ "$*" == *b.jpg* ]]; then return 23; fi; command cp "$@"; }
if cmd_finish 2023 --yes --cleanup; then exit 99; fi
[[ -f "$STACKS_DIR/2023/.env" ]]
[[ ! -f archive/2023/a.jpg && -f archive/2023/b.jpg ]]
if cmd_start 2023; then exit 98; fi
unset -f cp
compose() { [[ "$2" != up ]] || return 99; }
cmd_finish 2023 --yes
[[ ! -f archive/2023/b.jpg && -f archive/2023/.deleted/b.jpg ]]
''')
        self.assertTrue(json.loads(self.manifests()[0].read_text())['complete'])

    def test_retry_refuses_a_changed_destination(self):
        setup = self.setup_api([self.asset('keep.jpg')])
        self.bash(setup + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
cp() { return 23; }
if apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"; then exit 99; fi
unset -f cp
printf unrelated > archive/2023/.deleted/keep.jpg
manifest=$(pending_trash_manifest 2023)
if apply_trash_plan 2023 "$PWD/archive/2023" "$manifest" "$manifest"; then exit 98; fi
[[ $(cat archive/2023/keep.jpg) == 'original photo' ]]
[[ $(cat archive/2023/.deleted/keep.jpg) == unrelated ]]
''')

    def test_retry_requires_its_recovery_checkpoint(self):
        self.bash(self.setup_api([self.asset('keep.jpg')]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
cp() { return 23; }
if apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"; then exit 99; fi
unset -f cp
manifest=$(pending_trash_manifest 2023)
checkpoint=$(jq -r .checkpoint "$manifest")
rm -rf -- "$checkpoint"
if apply_trash_plan 2023 "$PWD/archive/2023" "$manifest" "$manifest"; then exit 98; fi
[[ -f archive/2023/keep.jpg && ! -e archive/2023/.deleted/keep.jpg ]]
''')

    def test_publication_interruption_is_recoverable(self):
        setup = self.setup_api([self.asset('keep.jpg')])
        script = self.prefix + setup + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
rm() {
  if [[ "$*" == "-- $PWD/archive/2023/keep.jpg" ]]; then
    sleep 30 & local child=$!; touch ready; wait "$child"
  fi
  command rm "$@"
}
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
'''
        process = subprocess.Popen(['bash', '-c', script], cwd=self.root,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while not (self.root / 'ready').exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue((self.root / 'ready').exists())
            os.killpg(process.pid, signal.SIGTERM)
            process.communicate(timeout=5)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
        self.assertTrue((self.live / 'keep.jpg').exists())
        self.assertTrue((self.live / '.deleted/keep.jpg').exists())
        self.bash('''
manifest=$(pending_trash_manifest 2023)
apply_trash_plan 2023 "$PWD/archive/2023" "$manifest" "$manifest"
[[ ! -f archive/2023/keep.jpg && -f archive/2023/.deleted/keep.jpg ]]
''')

    def test_checkpoint_failure_and_cancellation_do_not_move_files(self):
        for hook in ['take_snapshot() { return 23; }',
                     'is_interactive() { return 0; }; confirm() { return 1; }']:
            with self.subTest(hook=hook):
                flags = '--yes --cleanup' if hook.startswith('take_snapshot') else ''
                result = self.bash(self.finish_setup([self.asset('keep.jpg')]) + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
''' + hook + f'\ncmd_finish 2023 {flags}', success=not flags)
                self.assertTrue((self.live / 'keep.jpg').exists())
                self.assertFalse((self.live / '.deleted').exists())
                self.assertTrue((self.tool / 'stacks/2023/.env').exists())
                if not flags:
                    self.assertIn('cancelled', result.stdout)

    def test_repeat_finish_does_not_require_immich_trash_cleanup(self):
        setup = self.finish_setup([self.asset('keep.jpg')])
        self.bash(setup + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
cmd_finish 2023 --yes
cmd_finish 2023 --yes
''')
        self.assertEqual(len(self.manifests()), 1)
        self.assertTrue((self.live / '.deleted/keep.jpg').exists())

    def test_retention_and_exclusions_preserve_other_settings(self):
        self.bash(self.setup_api([]) + '''
ensure_year_safety 2023
ensure_year_safety 2023
''')
        state = json.loads((self.root / 'trash-api.json').read_text())
        self.assertEqual(state['config']['trash'], dict(enabled=True, days=36500))
        self.assertEqual(state['config']['other'], dict(preserved=True))
        self.assertEqual(set(state['library']['exclusionPatterns']), {'**/private/**', '**/.deleted/**'})
        self.assertEqual(sum(r[0] == 'PUT' and r[1] == 'admin/config' for r in self.requests()), 1)
        self.assertEqual(sum(r[1].endswith('/scan') for r in self.requests()), 1)

    def test_retention_never_shortens_a_longer_existing_value(self):
        setup = self.setup_api([])
        state = json.loads((self.root / 'trash-api.json').read_text())
        state['config']['trash'] = dict(enabled=True, days=40000)
        (self.root / 'trash-api.json').write_text(json.dumps(state))
        self.bash(setup + 'ensure_year_safety 2023')
        self.assertFalse(any(method == 'PUT' and endpoint == 'admin/config'
                             for method, endpoint, _ in self.requests()))

    def test_missing_original_blocks_completion(self):
        self.bash(self.finish_setup([self.asset('missing.jpg')]) + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
if cmd_finish 2023 --yes --cleanup; then exit 99; fi
[[ -f "$STACKS_DIR/2023/.env" ]]
''')

    def test_checkpoints_include_deleted_files(self):
        self.bash(self.setup_api([self.asset('keep.jpg')]) + '''
collect_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
apply_trash_plan 2023 "$PWD/archive/2023" "$PWD/plan.json"
snapshot=$(take_snapshot 2023 "$PWD/archive/2023")
[[ -f "$snapshot/.deleted/keep.jpg" ]]
''')

    def test_safety_update_must_be_verified(self):
        self.bash(self.setup_api([], ignore_updates=True) + 'ensure_year_safety 2023', success=False)

    def test_existing_and_new_library_exclusions(self):
        for existing in [False, True]:
            with self.subTest(existing=existing):
                setup = self.setup_api([])
                if not existing:
                    state = json.loads((self.root / 'trash-api.json').read_text())
                    state['library'] = None
                    (self.root / 'trash-api.json').write_text(json.dumps(state))
                self.bash(setup + 'ensure_library http://fixture token owner /import/2023 "Year 2023"')
                state = json.loads((self.root / 'trash-api.json').read_text())
                self.assertIn('**/.deleted/**', state['library']['exclusionPatterns'])
                if existing:
                    self.assertIn('**/private/**', state['library']['exclusionPatterns'])


if __name__ == '__main__':
    unittest.main()
