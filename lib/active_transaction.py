"""Journaled file publication for an active review.

The caller must hold the review locks and arrange an independent remote stack
supervisor before pausing Immich.  This module does not control the stack.
"""
from __future__ import annotations

import copy
from pathlib import Path
import uuid

from active_sync import ActivePlan, state_after_active
from source_sync import LocalStore, SyncError, atomic_json, fsync_dir, read_json, safe_path, same_entry


class ActiveTransaction:
    def __init__(self, year: str, archive: Path, directory: Path):
        if len(year) != 4 or not year.isascii() or not year.isdigit():
            raise SyncError('Expected a four-digit year')
        self.year, self.archive, self.directory = year, Path(archive), Path(directory)
        self.journal = self.directory / f'{year}.active.pending.json'
        self.baseline = self.directory / f'{year}.active-baseline.json'
        self.store = LocalStore(self.archive, self.directory / 'archive' / year)

    def prepare(self, plan: ActivePlan, before_archive: dict, before_worker: dict, *, trash_snapshot=None,
                asset_versions=None, sync_state=None):
        if self.journal.exists():
            raise SyncError(f'{self.year} has a pending active synchronization')
        after_archive, after_worker = copy.deepcopy(before_archive), copy.deepcopy(before_worker)
        for write in plan.archive_writes:
            source = before_worker.get(write.worker_source)
            if not source or source.get('sha256') != write.sha256:
                raise SyncError(f'Working sync source changed: {write.worker_source!r}')
            after_archive[write.destination] = copy.deepcopy(source)
        for upload in plan.worker_uploads:
            source = before_archive.get(upload.archive_source)
            if not source or source.get('sha256') != upload.sha256:
                raise SyncError(f'Archive sync source changed: {upload.archive_source!r}')
            if upload.destination in before_worker:
                raise SyncError(f'Working sync destination exists: {upload.destination!r}')
            after_worker[upload.destination] = copy.deepcopy(source)
        for path in plan.archive_removals:
            if path not in before_archive:
                raise SyncError(f'Archive sync source is missing: {path!r}')
            after_archive.pop(path)
        # Active sync may add worker files, but never replace or remove one: in
        # particular, Immich Trash keeps its original files until Finish.
        if any(not same_entry(after_worker.get(p), entry) for p, entry in before_worker.items()):
            raise SyncError('An active synchronization cannot replace working files')
        next_state = (state_after_active(sync_state, self.year, after_archive, after_worker, trash_snapshot or {})
                      if sync_state is not None else None)
        state = {'version': 1, 'id': uuid.uuid4().hex, 'year': self.year, 'phase': 'prepared',
                 'before_archive': before_archive, 'before_worker': before_worker,
                 'after_archive': after_archive, 'after_worker': after_worker,
                 'fetch': [{'path': w.worker_source, 'entry': before_worker[w.worker_source]}
                           for w in plan.archive_writes],
                 'upload': [{'path': u.archive_source, 'entry': before_archive[u.archive_source]}
                            for u in plan.worker_uploads],
                 'baseline': plan.baseline, 'trash_snapshot': trash_snapshot,
                 'asset_versions': asset_versions, 'sync_state': next_state}
        atomic_json(self.journal, state)

    def resume(self, worker):
        pending = read_json(self.journal)
        if not isinstance(pending, dict) or pending.get('version') != 1 or pending.get('year') != self.year:
            raise SyncError('Invalid or missing active synchronization journal')
        transaction = pending['id']
        worker.call('begin', transaction=transaction)
        for item in pending['fetch']:
            worker.fetch(item['path'], item['entry'], self.store)
        for item in pending['upload']:
            self.store.cache_file(safe_path(self.archive, item['path']), item['entry'])
        missing = set(worker.call('missing', digests=[item['entry']['sha256'] for item in pending['upload']]))
        for item in pending['upload']:
            if item['entry']['sha256'] in missing:
                worker.upload(item['entry'], self.store)
                missing.remove(item['entry']['sha256'])
        worker.call('apply', transaction=transaction, before=pending['before_worker'], after=pending['after_worker'])
        self.store.apply(transaction, pending['before_archive'], pending['after_archive'])
        worker.call('end', transaction=transaction)
        pending['phase'] = 'applied'
        atomic_json(self.journal, pending)

    def commit(self):
        """Finalize only after the caller confirms the remote stack recovered."""
        pending = read_json(self.journal)
        if (not isinstance(pending, dict) or pending.get('version') != 1 or
                pending.get('year') != self.year or pending.get('phase') != 'applied'):
            raise SyncError('Active synchronization has not been applied')
        if pending.get('sync_state') is not None:
            atomic_json(self.directory / 'state.json', pending['sync_state'])
        atomic_json(self.baseline, {'version': 1, 'files': pending['baseline']})
        self.journal.unlink()
        fsync_dir(self.journal.parent)
