"""Favorites round trips against a stateful mock of the pinned Immich HTTP API."""

import json
import shlex
import unittest

import test_regressions as fixtures
import test_workflow as workflow_fixtures


MOCK_API = r'''
import json
from pathlib import Path
import sys

args = sys.argv[1:]
method = args[args.index('-X') + 1]
url = next(arg for arg in args if arg.startswith('http://'))
endpoint = url.split('/api/')[1]
body = json.loads(args[args.index('--data-binary') + 1]) if '--data-binary' in args else None
path = Path('api-state.json')
state = json.loads(path.read_text())
with Path('requests.jsonl').open('a') as log:
    log.write(json.dumps([method, endpoint, body]) + '\n')
if state.get('fail') == endpoint:
    sys.exit(22)

result = None
assets = state['assets']
if endpoint.startswith('queues/'):
    queue = endpoint.split('/')[1]
    failed = int(state.get('failed_queue') == queue)
    active = state.get('busy', {}).get(queue, 0)
    if active:
        state['busy'][queue] -= 1
    result = dict(name=queue, isPaused=False, statistics=dict(
        active=int(active > 0), waiting=0, delayed=0, paused=0, failed=failed))
    if state.get('invalid_queue'):
        result = {}
elif endpoint == 'tags':
    if method == 'PUT':
        assert body == {'tags': ['Favorite']}
        state['tag'] = 'favorite-tag'
    result = ([dict(id=state['tag'], name='Favorite', value='Favorite')] if state.get('tag') else [])
    result += [dict(id='nested', name='Favorite', value='Other/Favorite')]
elif endpoint == 'search/metadata':
    assert body['libraryId'] == state.get('library', 'library')
    assert body['withDeleted'] and body['withStacked']
    selected = [asset for asset in assets if asset.get('library', 'library') == body['libraryId']]
    if body.get('tagIds'):
        assert body['tagIds'] == [state['tag']]
        selected = [asset for asset in selected if 'Favorite' in asset['tags']]
    # Small pages exercise pagination even with a tiny photo archive.
    start = (body['page'] - 1) * 2
    page = selected[start:start + 2]
    next_page = str(body['page'] + 1) if start + 2 < len(selected) else None
    result = dict(assets=dict(items=page, nextPage=next_page))
    if state.get('invalid_search'):
        result = dict(assets=dict(items=page, nextPage='1'))
elif endpoint == 'assets':
    assert method == 'PUT' and body['isFavorite'] is True
    for asset in assets:
        if asset['id'] in body['ids']:
            asset['isFavorite'] = True
elif endpoint.startswith('tags/'):
    assert endpoint == 'tags/' + state['tag'] + '/assets'
    result = []
    for asset in assets:
        if asset['id'] not in body['ids']:
            continue
        success = not state.get('partial_failure')
        result.append(dict(id=asset['id'], success=success))
        if success:
            if method == 'PUT':
                assert 'Favorite' not in asset['tags']
                asset['tags'].append('Favorite')
            else:
                assert method == 'DELETE'
                asset['tags'].remove('Favorite')
            # Emulate Immich's sidecar write without touching image contents.
            sidecar = Path('archive/2023') / (asset['id'] + '.jpg.xmp')
            sidecar.write_text(json.dumps(dict(tags=asset['tags'], rating=asset['rating'])))
            if state.get('fail_after_write'):
                state['failed_queue'] = 'sidecar'
else:
    raise AssertionError((method, endpoint, body))
path.write_text(json.dumps(state))
if result is not None:
    print(json.dumps(result))
'''


class FavoritesTests(unittest.TestCase):
    setUp = fixtures.RegressionTests.setUp
    bash = fixtures.RegressionTests.bash

    def setup_api(self, assets, **options):
        (self.root / 'fake_api.py').write_text(MOCK_API)
        self.save_state(dict(assets=assets, **options))
        return '''
mkdir -p "$STACKS_DIR/2023"
login_token() { echo token; }
find_library() { echo library; }
curl() { python3 "$PWD/fake_api.py" "$@"; }
sleep() { :; }
'''

    def save_state(self, state):
        (self.root / 'api-state.json').write_text(json.dumps(state))

    def load_state(self):
        return json.loads((self.root / 'api-state.json').read_text())

    def requests(self):
        return [json.loads(line) for line in (self.root / 'requests.jsonl').read_text().splitlines()]

    def asset(self, name, favorite=False, tags=(), **options):
        return dict(id=name, isFavorite=favorite, tags=list(tags), isOffline=False, rating=4, **options)

    def test_finish_exports_hearts_and_preserves_other_tags_and_rating(self):
        setup = self.setup_api([
            self.asset('001'), self.asset('003', True, ['Holiday']), self.asset('004'),
            self.asset('other-year', True, library='other-library'),
        ])
        self.bash(setup + 'sync_favorites 2023 export')
        self.assertEqual(self.load_state()['assets'][1]['tags'], ['Holiday', 'Favorite'])
        sidecar = json.loads((self.live / '003.jpg.xmp').read_text())
        self.assertEqual(sidecar, dict(tags=['Holiday', 'Favorite'], rating=4))
        self.assertFalse((self.live / '001.jpg.xmp').exists())
        self.assertFalse((self.live / 'other-year.jpg.xmp').exists())
        self.assertEqual((self.live / 'keep.jpg').read_text(), 'original photo')
        requests_before = len(self.requests())
        self.bash(setup + 'sync_favorites 2023 export')
        self.assertFalse(any(endpoint.startswith('tags/') for _, endpoint, _ in self.requests()[requests_before:]))

    def test_new_database_restores_favorites_from_imported_tags(self):
        setup = self.setup_api([self.asset('003', tags=['Favorite', 'Holiday']), self.asset('004')], tag='favorite-tag')
        self.bash(setup + 'sync_favorites 2023 restore')
        self.assertTrue(self.load_state()['assets'][0]['isFavorite'])
        self.assertFalse(self.load_state()['assets'][1]['isFavorite'])
        self.assertFalse(any(endpoint.startswith('tags/') for _, endpoint, _ in self.requests()))
        # Cleanup removes this DB's IDs. Reimporting the XMP produces new IDs.
        (self.tool / 'stacks/2023/.favorite-assets.json').unlink()
        state = self.load_state()
        state['assets'][0].update(id='new-003', isFavorite=False)
        self.save_state(state)
        self.bash(setup + 'sync_favorites 2023 restore')
        self.assertTrue(self.load_state()['assets'][0]['isFavorite'])

    def test_unfavorite_survives_resume_and_removes_only_reserved_tag(self):
        setup = self.setup_api([self.asset('003', tags=['Holiday', 'Favorite'])], tag='favorite-tag')
        self.bash(setup + 'sync_favorites 2023 restore')
        state = self.load_state()
        state['assets'][0]['isFavorite'] = False
        self.save_state(state)
        self.bash(setup + 'sync_favorites 2023 restore\nsync_favorites 2023 export')
        self.assertFalse(self.load_state()['assets'][0]['isFavorite'])
        self.assertEqual(self.load_state()['assets'][0]['tags'], ['Holiday'])
        self.assertEqual(json.loads((self.live / '003.jpg.xmp').read_text())['rating'], 4)

    def test_removing_last_tag_writes_empty_tags(self):
        setup = self.setup_api([self.asset('003', tags=['Favorite'])], tag='favorite-tag')
        self.bash(setup + 'sync_favorites 2023 restore')
        state = self.load_state()
        state['assets'][0]['isFavorite'] = False
        self.save_state(state)
        self.bash(setup + 'sync_favorites 2023 export')
        self.assertEqual(json.loads((self.live / '003.jpg.xmp').read_text())['tags'], [])

    def test_newly_imported_assets_restore_without_replaying_old_ones(self):
        setup = self.setup_api([self.asset('old', tags=['Favorite'])], tag='favorite-tag')
        self.bash(setup + 'sync_favorites 2023 restore')
        state = self.load_state()
        state['assets'][0]['isFavorite'] = False
        state['assets'].append(self.asset('new', tags=['Favorite']))
        self.save_state(state)
        self.bash(setup + 'sync_favorites 2023 export')
        old, new = self.load_state()['assets']
        self.assertFalse(old['isFavorite'])
        self.assertEqual(old['tags'], [])
        self.assertTrue(new['isFavorite'])

    def test_recreated_library_does_not_reuse_initialization_state(self):
        setup = self.setup_api([self.asset('003', tags=['Favorite'])], tag='favorite-tag')
        self.bash(setup + 'sync_favorites 2023 restore')
        state = self.load_state()
        state['assets'][0]['isFavorite'] = False
        self.save_state(state)
        state_file = self.tool / 'stacks/2023/.favorite-assets.json'
        initialized = json.loads(state_file.read_text())
        initialized['libraryId'] = 'discarded-library'
        state_file.write_text(json.dumps(initialized))
        self.bash(setup + 'sync_favorites 2023 restore')
        self.assertTrue(self.load_state()['assets'][0]['isFavorite'])

    def test_offline_assets_are_not_written(self):
        asset = self.asset('missing', True)
        asset['isOffline'] = True
        setup = self.setup_api([asset])
        self.bash(setup + 'sync_favorites 2023 export')
        self.assertFalse(any(endpoint.startswith('tags/') for _, endpoint, _ in self.requests()))
        self.assertFalse((self.live / 'missing.jpg.xmp').exists())

    def test_import_and_sidecar_jobs_are_waited_for(self):
        setup = self.setup_api([self.asset('003', True)], busy={'library': 1, 'metadataExtraction': 2, 'sidecar': 3})
        self.bash(setup + 'sync_favorites 2023 export')
        requests = self.requests()
        first_search = next(i for i, (_, endpoint, _) in enumerate(requests) if endpoint == 'search/metadata')
        self.assertGreaterEqual(sum(endpoint == 'queues/sidecar' for _, endpoint, _ in requests[:first_search]), 5)
        last_tag = max(i for i, (_, endpoint, _) in enumerate(requests) if endpoint.startswith('tags/'))
        self.assertGreater(sum(endpoint == 'queues/sidecar' for _, endpoint, _ in requests[last_tag:]), 1)

    def test_failed_api_jobs_and_invalid_responses_abort_without_state(self):
        for options in [dict(fail='tags'), dict(failed_queue='sidecar'), dict(invalid_queue=True),
                        dict(invalid_search=True), dict(partial_failure=True), dict(fail_after_write=True)]:
            with self.subTest(options=options):
                setup = self.setup_api([self.asset('003', True)], **options)
                self.bash(setup + 'sync_favorites 2023 export', success=False)
                self.assertFalse((self.tool / 'stacks/2023/.favorite-assets.json').exists())

    def test_timeout_is_actionable(self):
        setup = self.setup_api([], busy={'library': 100000})
        result = self.bash(setup + 'FAVORITE_SYNC_TIMEOUT=1 sync_favorites 2023 restore', success=False)
        self.assertIn('timed out', result.stderr)

    def test_requests_are_batched_and_check_every_result(self):
        ids = [str(i) for i in range(1001)]
        request_file = self.root / 'ids.json'
        request_file.write_text(json.dumps(ids))
        self.bash('''
favorites_api() {
  printf '%s\\n' "$3" >> "$PWD/batches.jsonl"
  jq '[.ids[] | {id:.,success:true}]' <<< "$3"
}
''' + f'favorites_update PUT tags/favorite-tag/assets {shlex.quote(str(request_file))}')
        batches = [json.loads(line)['ids'] for line in (self.root / 'batches.jsonl').read_text().splitlines()]
        self.assertEqual([len(batch) for batch in batches], [500, 500, 1])
        self.assertEqual(sum(batches, []), ids)

    def test_start_restores_before_browser_and_finish_exports_before_stop(self):
        self.bash(workflow_fixtures.WorkflowTests.prepare_stack(self) + '''
touch "$STACKS_DIR/2023/.configured"
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
cmd_start 2023 --open
cmd_finish 2023 --yes
''')
        events = (self.root / 'events').read_text()
        self.assertLess(events.index('favorites 2023 restore'), events.index('browser'))
        self.assertLess(events.index('favorites 2023 export'), events.index('compose 2023 stop'))

    def test_finish_failure_pauses_and_preserves_database(self):
        self.bash(workflow_fixtures.WorkflowTests.prepare_stack(self) + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
sync_favorites() { return 8; }
if cmd_finish 2023 --yes --cleanup; then exit 90; fi
[[ -f "$STACKS_DIR/2023/.env" ]]
[[ $(stack_activity 2023) == inactive ]]
jq -e '.finished == false' "$(workflow_file 2023)" >/dev/null
''')
        self.assertNotIn('down', (self.root / 'events').read_text())

    def test_paused_finish_starts_existing_stack_to_export_then_pauses(self):
        self.bash(workflow_fixtures.WorkflowTests.prepare_stack(self) + '''
take_snapshot 2023 "$PWD/archive/2023" >/dev/null
printf '[]' > "$PWD/containers.json"
cmd_finish 2023 --yes
''')
        events = (self.root / 'events').read_text()
        self.assertLess(events.index('up -d'), events.index('favorites 2023 export'))
        self.assertLess(events.index('favorites 2023 export'), events.index('compose 2023 stop'))

    def test_paused_finish_start_failure_still_stops_partial_stack(self):
        self.bash(workflow_fixtures.WorkflowTests.prepare_stack(self) + '''
stack_activity() { echo inactive; }
compose() { echo "$*" >> "$PWD/events"; [[ "$*" != '2023 up -d' ]]; }
if finish_favorites 2023; then exit 90; fi
''')
        events = (self.root / 'events').read_text()
        self.assertIn('2023 stop', events)
        self.assertNotIn('favorites', events)


if __name__ == '__main__':
    unittest.main()
