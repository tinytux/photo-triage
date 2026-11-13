"""Remote-side guard for pausing and restarting a review during active sync.

Run the guard independently of the laptop connection. A service manager must
also invoke ``recover`` after abnormal termination, including SIGKILL.
"""
from __future__ import annotations

import time
import fcntl
from pathlib import Path

from immich_trash import collect_trash
from source_sync import SyncError, atomic_json, read_json


class SyncGuard:
    def __init__(self, runtime, directory: Path, transaction: str, *, lease_seconds=30,
                 clock=time.time, sleep=time.sleep):
        if (len(transaction) != 32 or any(c not in '0123456789abcdef' for c in transaction) or
                lease_seconds <= 0):
            raise SyncError('Invalid remote sync guard configuration')
        self.runtime, self.directory, self.transaction = runtime, Path(directory), transaction
        self.lease_seconds, self.clock, self.sleep = lease_seconds, clock, sleep
        self.state_file = self.directory / 'status.json'
        self.trash_file = self.directory / 'trash.json'
        self.versions_file = self.directory / 'versions.json'
        self.heartbeat = self.directory / 'heartbeat.json'
        self.release_file = self.directory / 'release.json'

    def _status(self, phase, *, error=None):
        state = {'version': 1, 'year': self.runtime.year, 'transaction': self.transaction, 'phase': phase}
        if error:
            state['error'] = str(error)
        atomic_json(self.state_file, state)

    def _restart(self, *, scan):
        # Never bring Immich back while a coordinator is still applying files.
        # The worker holds this same lock until its SSH connection closes.
        directory = self.runtime.snapshots / self.runtime.year
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / '.workflow.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if self.runtime.stack.activity() != 'active':
                self.runtime.stack.start()
            self.runtime.api.wait_for_server()
            if scan:
                self.runtime.api.login()
                self.runtime.stack.scan(self.runtime.api)

    def _snapshot(self):
        """Record observable asset versions without trusting display names."""
        api = self.runtime.api
        library = api.library(self.runtime.year)['id']
        result = {}
        for asset in api.assets(library):
            identity = asset.get('id')
            if (not isinstance(identity, str) or not identity or identity in result or
                    not isinstance(asset.get('originalPath'), str) or
                    not isinstance(asset.get('isTrashed'), bool) or
                    not isinstance(asset.get('isFavorite'), bool)):
                raise SyncError('Cannot verify unique Immich asset identities')
            exif = asset.get('exifInfo') or {}
            tags = asset.get('tags') or []
            if not isinstance(exif, dict) or not isinstance(tags, list):
                raise SyncError('Cannot verify Immich metadata')
            result[identity] = {
                'originalPath': asset.get('originalPath'), 'updatedAt': asset.get('updatedAt'),
                'isTrashed': asset.get('isTrashed'), 'isFavorite': asset.get('isFavorite'),
                'rating': exif.get('rating'), 'description': exif.get('description'),
                'tags': sorted(str(tag.get('id', '')) for tag in tags if isinstance(tag, dict)),
            }
        return result

    def run(self):
        """Capture Trash, pause under a lease, and always attempt to restart."""
        self.directory.mkdir(parents=True, exist_ok=True)
        self._status('preparing')
        runtime = self.runtime
        if runtime.stack.activity() != 'active':
            raise SyncError('An active review is required for reconnect synchronization')
        path = runtime.photo_path()
        runtime.api.login()
        runtime.api.ensure_safety(runtime.year)
        runtime.api.synchronize_favorites(runtime.year, runtime.stack.directory / '.favorite-assets.json')
        before = self._snapshot()
        trash = collect_trash(runtime.api, runtime.year, path, already_preserved=runtime._already_preserved)
        if self._snapshot() != before:
            raise SyncError('Immich changed during export; retry after reviewers pause')
        atomic_json(self.trash_file, trash)
        atomic_json(self.versions_file, before)
        # Persist the restart obligation before stopping Docker. Recovery may
        # start an already-running stack; Compose up is idempotent.
        self._status('stopping')
        completed = False
        try:
            runtime.stack.stop()
            if runtime.stack.activity() != 'inactive':
                raise SyncError('Cannot verify that the review stack paused')
            self._status('paused')
            deadline = self.clock() + self.lease_seconds
            while True:
                release = read_json(self.release_file, {})
                if release:
                    if (not isinstance(release, dict) or release.get('transaction') != self.transaction or
                            release.get('result') not in ('committed', 'cancelled')):
                        raise SyncError('Invalid remote sync release')
                    completed = release['result'] == 'committed'
                    break
                heartbeat = read_json(self.heartbeat, {})
                if heartbeat:
                    if not isinstance(heartbeat, dict) or heartbeat.get('transaction') != self.transaction:
                        raise SyncError('Invalid remote sync heartbeat')
                    if not isinstance(heartbeat.get('sequence'), int) or isinstance(heartbeat['sequence'], bool):
                        raise SyncError('Invalid remote sync heartbeat')
                    sequence = heartbeat['sequence']
                    if sequence > getattr(self, '_sequence', -1):
                        self._sequence = sequence
                        deadline = self.clock() + self.lease_seconds
                if self.clock() >= deadline:
                    break
                self.sleep(1)
        finally:
            try:
                self._status('restarting')
                self._restart(scan=False)
            except Exception as exc:
                self._status('restart_failed', error=exc)
                raise
            if completed:
                try:
                    runtime.api.login()
                    after = self._snapshot()
                    if any(after.get(identity) != value for identity, value in before.items()):
                        raise SyncError('Immich changed during sync; review the pending transaction')
                    runtime.stack.scan(runtime.api)
                except Exception as exc:
                    self._status('conflict', error=exc)
                    raise
            self._status('running' if completed else 'interrupted')
        return completed

    def recover(self):
        """Service-manager fallback after abrupt guard termination."""
        state = read_json(self.state_file, {})
        if (not isinstance(state, dict) or state.get('version') != 1 or
                state.get('transaction') != self.transaction or state.get('year') != self.runtime.year):
            raise SyncError('Invalid remote sync guard state')
        if state.get('phase') == 'preparing':
            self._status('failed', error='Remote sync stopped before pausing the review')
            return
        if state.get('phase') in ('stopping', 'paused', 'restarting', 'restart_failed'):
            try:
                self._restart(scan=False)
                self._status('interrupted')
            except Exception as exc:
                self._status('restart_failed', error=exc)
                raise
