"""Location-aware coordination for laptop and Proxmox review workers."""
from __future__ import annotations

import copy
from pathlib import Path
import uuid

from active_controller import ActiveController, LocalGuard, RemoteGuard
from recreate_worker import equal_contents
from review_locations import ReviewLocations
from source_sync import LocalStore, SyncError, atomic_json, describe, file_paths, fsync_dir, inventory, read_json, safe_path
from sync_coordinator import Client, Coordinator
from source_albums import NAMES, source_paths


class DualCoordinator(Coordinator):
    def __init__(self, profile, tool, *, local_working_root=None, client_factory=Client):
        tool = Path(tool).resolve()
        profile = copy.deepcopy(profile)
        local = Path(local_working_root or tool / 'working').resolve()
        roots = [Path(profile['archive_root']).resolve(), Path(profile['state_root']).resolve()]
        roots.extend(Path(source['path']).resolve() for source in profile['sources'])
        if local == Path('/') or any(local == root or local in root.parents or root in local.parents for root in roots):
            raise SyncError('Local working storage overlaps a source, archive, or sync state')
        self.profile, self.local_working_root = profile, local
        self.worker_factory = client_factory
        self.location_store = ReviewLocations(Path(profile['state_root']), local_working_root=local)
        # The published catalog is bound to its archive and remote profile; the
        # local working root is bound separately in the location state.
        binding = {'archive_root': profile['archive_root'], 'remote': profile.get('remote'),
                   'working_root': profile.get('working_root')}
        super().__init__(self._location_config('local'), tool, client_factory, binding=binding)

    def _location_config(self, location):
        if location not in ('local', 'remote'):
            raise SyncError('Choose local or remote review')
        config = copy.deepcopy(self.profile)
        if location == 'local':
            config.pop('remote', None)
            config['working_root'] = str(self.local_working_root)
            config['web_host'] = 'localhost'
        elif not config.get('remote'):
            raise SyncError('No Proxmox worker is configured')
        else:
            config.pop('working_root', None)
        return config

    def choose_location(self, location):
        self.config = self._location_config(location)

    def _pending_files(self):
        files = []
        for suffix in ('pending', 'add.pending', 'active.pending', 'handoff.pending'):
            files.extend(self.directory.glob(f'????.{suffix}.json'))
        return sorted(set(files))

    def _pending(self, year):
        return bool(self._pending_files())

    def _reject_other_pending(self, year):
        pending = next((path for path in self._pending_files() if path.name[:4] != year), None)
        if pending:
            raise SyncError(f'Recover the pending transaction for {pending.name[:4]} first')

    def _clear_active_baseline(self, year):
        baseline = self.directory / f'{year}.active-baseline.json'
        if baseline.exists():
            baseline.unlink()
            fsync_dir(self.directory)

    def _seed_worker(self, year):
        """Stage the published archive as a fresh worker generation."""
        state = self.state['years'].get(year)
        if state and not state.get('finished'):
            raise SyncError('Finish and publish the previous review before switching locations')
        expected = {}
        if state:
            for entity in state.get('entities', {}).values():
                expected.update(file_paths(entity.get('a')))
        archive = self.archive / year
        observed = inventory(archive)
        if state and (not archive.is_dir() or not equal_contents(expected, observed)):
            raise SyncError('Published archive differs from its saved state; resolve it before switching')
        if not state:
            expected = observed
        cache = LocalStore(archive, self.directory / 'archive' / year)
        with self.client_factory(self.config, self.tool, year) as worker:
            if worker.call('status').get('activity') != 'inactive':
                raise SyncError('The destination year must be stopped before switching locations')
            pending = worker.call('handoff-status')
            if pending:
                if not equal_contents(expected, pending.get('archive', {})):
                    raise SyncError('Pending handoff does not match the published archive')
            else:
                missing = set(worker.call('missing', digests=list({e['sha256'] for e in expected.values()})))
                for path, entry in sorted(expected.items()):
                    if entry['sha256'] in missing:
                        cache.cache_file(safe_path(archive, path), entry)
                        worker.upload(entry, cache)
                        missing.remove(entry['sha256'])
                worker.call('handoff-stage', files=expected)
            if not equal_contents(expected, inventory(archive)):
                raise SyncError('Published archive changed during handoff')
            worker.call('handoff-resume')

    def start_review(self, year, location, *, browser=False):
        with self.location_store.locked() as locations:
            previous = locations.status(year)
            if previous is None and self.state['years'].get(year) and not self.state['years'][year].get('finished'):
                raise SyncError('The existing review location is unknown; finish it before assigning a location')
            if (previous and previous['location'] != location and self.state['years'].get(year) and
                    not self.state['years'][year].get('finished')):
                raise SyncError('Finish and publish the previous review before switching locations')
            locations.begin(year, location, pending=self._pending(year))
            self.choose_location(location)
            resumed = locations.status(year)
            changing = previous is None or previous['location'] != location or previous['phase'] == 'starting'
            if not resumed.get('seeded'):
                if changing:
                    self._seed_worker(year)
                locations.mark_seeded(year)
            super().start(year, browser)
            self._clear_active_baseline(year)
            locations.set_phase(year, 'active')
            self._try_albums(year)

    def _albums_enabled(self):
        return set(NAMES).issubset({source['id'] for source in self.profile['sources']})

    def _sync_albums(self, year):
        if not self._albums_enabled():
            raise SyncError('User1 and User2 sources are not both configured')
        if self._pending_files():
            raise SyncError('Finish pending synchronization before updating albums')
        paths, complete, unresolved = source_paths(self.state, year)
        with self.client_factory(self.config, self.tool, year) as worker:
            result = worker.call('source-albums', paths=paths, complete=complete)
        print(result)
        if unresolved:
            print(f'{unresolved} photos have no recorded first phone source; album removals were deferred.')

    def _try_albums(self, year):
        if not self._albums_enabled():
            return
        try:
            self._sync_albums(year)
        except (OSError, SyncError) as exc:
            print(f'Album synchronization needs a retry: {exc}')

    def sync_albums(self, year):
        with self.location_store.locked() as locations:
            current = locations.status(year)
            if not current or current['phase'] != 'active':
                raise SyncError('Start the review before synchronizing albums')
            self.choose_location(current['location'])
            self._sync_albums(year)

    def add(self, year, dry_run=False):
        result = super().add(year, dry_run)
        if not dry_run:
            self._try_albums(year)
        return result

    def pause_review(self, year):
        with self.location_store.locked() as locations:
            current = locations.status(year)
            if not current:
                raise SyncError('No review location is recorded for this year')
            self.choose_location(current['location'])
            with self.client_factory(self.config, self.tool, year) as worker:
                output = worker.call('command', command='stop')
            locations.set_phase(year, 'paused')
            return output

    def finish_review(self, year, *, cleanup=False):
        with self.location_store.locked() as locations:
            current = locations.status(year)
            if not current:
                raise SyncError('No review location is recorded for this year')
            if (self.directory / f'{year}.active.pending.json').exists():
                raise SyncError('Recover the pending active synchronization before finishing')
            self._reject_other_pending(year)
            self.choose_location(current['location'])
            self.synchronize(year, 'publish', cleanup=cleanup)
            self._clear_active_baseline(year)
            locations.set_phase(year, 'finished', published=True)

    def assign_year(self, year, source_id, relative):
        source = next((source for source in self.config['sources'] if source['id'] == source_id), None)
        if not source or not relative:
            raise SyncError('Choose a configured source and relative path')
        entry = describe(safe_path(Path(source['path']), relative))
        self.state['assignments'][source_id + ':' + relative] = {'year': year, 'sha256': entry['sha256']}
        atomic_json(self.state_file, self.state)

    def sync_review(self, year):
        with self.location_store.locked() as locations:
            current = locations.status(year)
            if not current or current['phase'] != 'active':
                raise SyncError('Start the review before synchronizing')
            self._reject_other_pending(year)
            self.choose_location(current['location'])
            if self.pending_file(year).exists():
                raise SyncError('Recover the pending publication before active synchronization')
            if self.add_pending_file(year).exists():
                self.add(year)
            # Source scanning normally happens after active edits are synced.
            # Pre-scan hashes so an already-imported worker file can be adopted
            # during this transaction when its exact content is waiting in a
            # configured source folder.
            source_items, _, _ = self.scan()
            source_digests = {}
            for item in source_items:
                digest = item['entry']['sha256']
                known = self.state['known'].get(digest, {})
                known_year = known.get('year')
                if known.get('rejected') or (known_year and known_year != year):
                    continue
                if item.get('year') == year or known_year == year:
                    source_digests[digest] = True
            guard_id = uuid.uuid4().hex
            guard = (RemoteGuard(self.config['remote'], year, guard_id) if current['location'] == 'remote'
                     else LocalGuard(self.tool, year, guard_id))
            if current['location'] == 'local':
                guard.recover_interrupted()
            client = lambda: self.client_factory(self.config, self.tool, year)
            controller = ActiveController(year, self.archive / year, self.directory,
                                          self.state['years'][year]['entities'], client, guard,
                                          sync_state=self.state, source_digests=source_digests)
            controller.run()
            self.state = read_json(self.state_file)
            self.cache = read_json(self.directory / 'source-cache.json', {})
            try:
                self.add(year)
            except (OSError, SyncError) as exc:
                raise SyncError(f'Review changes were synced; new photo upload needs a retry: {exc}') from exc
