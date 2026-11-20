"""Plan non-destructive publication while Immich keeps its Trash originals.

This module only computes a plan.  Applying one requires a durable journal and
an independently supervised worker; callers must not treat a plan as a commit.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Mapping

import copy
import uuid

from source_sync import MEDIA, SyncError, bundles, companion_paths, refresh_known_locations


@dataclass(frozen=True)
class ArchiveWrite:
    destination: str
    worker_source: str
    sha256: str


@dataclass(frozen=True)
class WorkerUpload:
    destination: str
    archive_source: str
    sha256: str


@dataclass(frozen=True)
class ActivePlan:
    archive_writes: tuple[ArchiveWrite, ...]
    worker_uploads: tuple[WorkerUpload, ...]
    archive_removals: tuple[str, ...]
    baseline: dict


def _digest(entry):
    return entry.get('sha256') if entry else None


def baseline_from_entities(entities: Mapping[str, dict]) -> dict:
    """Derive a logical active-review baseline from existing managed state."""
    result = {}
    for entity in entities.values():
        archive, worker = entity.get('a'), entity.get('w')
        if not worker:
            if archive and not archive['path'].startswith('.deleted/'):
                raise SyncError('A published file is absent from the working baseline; finish reconciliation first')
            continue
        worker_path = worker['path']
        if worker_path.startswith('.deleted/'):
            if archive and archive['path'] != worker_path:
                raise SyncError('Rejected file paths differ in the saved baseline')
            continue
        if archive and archive['path'] not in (worker_path, '.deleted/' + worker_path):
            raise SyncError('Published and working paths differ; finish reconciliation first')
        worker_paths = {'original': worker_path, **companion_paths(worker_path)}
        archive_paths = ({'original': archive['path'], **companion_paths(archive['path'])} if archive else {})
        for role, entry in worker['files'].items():
            if role not in worker_paths:
                raise SyncError('Invalid saved working file role')
            path = worker_paths[role]
            prior = {}
            if archive and role in archive['files']:
                prior[archive_paths[role]] = archive['files'][role]['sha256']
            record = {'worker_sha256': entry['sha256'], 'archive_paths': prior}
            if path in result and result[path] != record:
                raise SyncError(f'A working file has conflicting saved associations: {path!r}')
            result[path] = record
        if archive and set(archive['files']) - set(worker['files']):
            raise SyncError('A published companion is missing from the working baseline')
    return result


def state_after_active(state: dict, year: str, after_archive: Mapping[str, dict],
                       after_worker: Mapping[str, dict], trashed: Mapping[str, str]) -> dict:
    """Record active Trash logically without moving originals on the worker."""
    updated = copy.deepcopy(state)
    old = updated['years'][year].get('entities', {})
    archive, worker = bundles(after_archive), bundles(after_worker)
    by_worker, by_archive = {}, {}
    for identity, entity in old.items():
        for index, key in ((by_worker, 'w'), (by_archive, 'a')):
            bundle = entity.get(key)
            if bundle:
                path = bundle['path']
                if path in index:
                    raise SyncError(f'Duplicate saved asset path: {path!r}')
                index[path] = identity
    entities, used = {}, set()
    for path, current in sorted(worker.items()):
        action = trashed.get(path)
        archive_path = '.deleted/' + path if action == 'move' else path
        published = archive.pop(archive_path, None)
        if published is None:
            raise SyncError(f'Working asset has no published counterpart: {path!r}')
        identity = by_worker.get(path) or by_archive.get(archive_path)
        if identity in used:
            raise SyncError(f'A saved asset maps to multiple working paths: {path!r}')
        if identity is None:
            identity = uuid.uuid4().hex
        entity = copy.deepcopy(old.get(identity, {}))
        entity.update(a=published, w=current, last=current)
        entity['active_trash'] = bool(current['media'] and action == 'move')
        entities[identity] = entity
        used.add(identity)
    for path, published in sorted(archive.items()):
        if not path.startswith('.deleted/'):
            raise SyncError(f'Published asset has no working counterpart: {path!r}')
        identity = by_archive.get(path)
        if identity in used:
            identity = None
        if identity is None:
            identity = uuid.uuid4().hex
        entity = copy.deepcopy(old.get(identity, {}))
        entity.update(a=published, w=None, last=published, active_trash=False)
        entities[identity] = entity
        used.add(identity)
    for identity, entity in old.items():
        if identity not in used and entity.get('hashes'):
            # Keep historic hashes even when both current copies were removed.
            entities[identity] = dict(entity, a=None, w=None)
    updated['years'][year]['entities'] = entities
    updated['years'][year]['finished'] = False
    refresh_known_locations(updated)
    return updated


def plan_active_sync(archive: Mapping[str, dict], worker: Mapping[str, dict],
                     previous: Mapping[str, dict], trashed: Mapping[str, str],
                     source_digests: Mapping[str, bool] | None = None) -> ActivePlan:
    """Compare two inventories and a stable Trash snapshot without writing files.

    ``previous`` maps original relative paths to the last published archive path
    and both SHA-256 digests. ``trashed`` maps worker paths to ``move`` or
    ``copy`` as recorded by the Trash inventory.  A ``copy`` preserves the
    original archive path as well, for sidecars or Live Photo companions still
    referenced by a kept asset.
    """
    for path, action in trashed.items():
        if (not path or path.startswith('/') or path.startswith('.deleted/') or
                any(part in ('', '.', '..') for part in path.split('/')) or action not in ('move', 'copy')):
            raise SyncError(f'Invalid Trash entry: {path!r}')
        if path not in worker:
            raise SyncError(f'Trash original is missing on the worker: {path!r}')

    writes, uploads, removals, updated = [], [], set(), {}
    source_digests = source_digests or {}
    claimed_archive, claimed_worker = set(), set()
    for path, baseline in sorted(previous.items()):
        if (not path or path.startswith('/') or path.startswith('.deleted/') or
                any(part in ('', '.', '..') for part in path.split('/'))):
            raise SyncError(f'Invalid active-sync path: {path!r}')
        prior_paths = baseline.get('archive_paths')
        if (not isinstance(prior_paths, dict) or
                set(prior_paths) - {path, '.deleted/' + path}):
            raise SyncError(f'Invalid active-sync baseline: {path!r}')
        remote = worker.get(path)
        if remote is None:
            raise SyncError(f'Working file disappeared during review: {path!r}')
        claimed_worker.add(path)
        for old_path, old_digest in prior_paths.items():
            claimed_archive.add(old_path)
            if _digest(archive.get(old_path)) != old_digest:
                raise SyncError(f'Published file changed since the previous sync: {old_path!r}')
        remote_digest = _digest(remote)
        if not remote_digest:
            raise SyncError(f'Invalid working file inventory: {path!r}')
        action = trashed.get(path)
        target_paths = ([path, '.deleted/' + path] if action == 'copy' else
                        ['.deleted/' + path] if action == 'move' else [path])
        for target in target_paths:
            existing = archive.get(target)
            if existing and target not in prior_paths and _digest(existing) != remote_digest:
                raise SyncError(f'Published destination is already occupied: {target!r}')
            if _digest(existing) != remote_digest:
                writes.append(ArchiveWrite(target, path, remote_digest))
            claimed_archive.add(target)
        removals.update(set(prior_paths) - set(target_paths))
        updated[path] = {'worker_sha256': remote_digest,
                         'archive_paths': {target: remote_digest for target in target_paths},
                         'trash_action': action}

    # Adopt new laptop additions and upload them to the worker.  Previously
    # rejected files are never inferred as new additions from .deleted/.
    for path in sorted(set(archive) - claimed_archive):
        if path.startswith('.deleted/'):
            continue
        entry = archive[path]
        if path in trashed:
            raise SyncError(f'Untracked file is already in Immich Trash: {path!r}')
        remote = worker.get(path)
        if remote and _digest(remote) != _digest(entry):
            raise SyncError(f'New file conflicts with the working copy: {path!r}')
        if remote is None:
            uploads.append(WorkerUpload(path, path, _digest(entry)))
        claimed_worker.add(path)
        updated[path] = {'worker_sha256': _digest(entry), 'archive_paths': {path: _digest(entry)},
                         'trash_action': None}

    # A source photo can already be present in Immich even though the regular
    # post-sync add scan has not catalogued it yet. Adopt only exact content
    # matches for the current year; unrelated worker files still fail closed.
    for path in sorted(set(worker) - claimed_worker):
        if path.startswith('.deleted/') or PurePosixPath(path).suffix.lower() not in MEDIA:
            continue
        digest = _digest(worker[path])
        if not digest or source_digests.get(digest) is not True:
            continue
        action = trashed.get(path)
        targets = ([path, '.deleted/' + path] if action == 'copy' else
                   ['.deleted/' + path] if action == 'move' else [path])
        for target in targets:
            existing = archive.get(target)
            if existing and _digest(existing) != digest:
                raise SyncError(f'Published destination is already occupied: {target!r}')
            if not existing:
                writes.append(ArchiveWrite(target, path, digest))
            claimed_archive.add(target)
        claimed_worker.add(path)
        updated[path] = {'worker_sha256': digest,
                         'archive_paths': {target: digest for target in targets},
                         'trash_action': action}

    # Immich can create a sidecar during the review even if the photo had none
    # at the baseline. By this point, new source-matched media and archive
    # additions have also been claimed, so their sidecars can be associated.
    known_media = set(previous) | {
        p for p in claimed_worker if PurePosixPath(p).suffix.lower() in MEDIA
    }
    for path in sorted(set(worker) - claimed_worker):
        if not path.lower().endswith('.xmp') or path.startswith('.deleted/'):
            continue
        associated = []
        for original in known_media:
            media = PurePosixPath(original)
            if media.suffix.lower() in MEDIA:
                companions = {original + '.xmp', str(media.with_suffix('')) + '.xmp'}
                if path in companions:
                    associated.append(original)
        if not associated:
            continue
        digest = _digest(worker[path])
        if not digest:
            raise SyncError(f'Invalid working file inventory: {path!r}')
        action = trashed.get(path)
        targets = ([path, '.deleted/' + path] if action == 'copy' else
                   ['.deleted/' + path] if action == 'move' else [path])
        for target in targets:
            existing = archive.get(target)
            if existing and _digest(existing) != digest:
                raise SyncError(f'New sidecar conflicts with the published archive: {target!r}')
            if existing is None:
                writes.append(ArchiveWrite(target, path, digest))
            claimed_archive.add(target)
        claimed_worker.add(path)
        updated[path] = {'worker_sha256': digest, 'archive_paths': {target: digest for target in targets},
                         'trash_action': action}

    # Unexpected worker additions require reconciliation with the shared
    # catalog; never guess that they are safe to republish.
    unexpected = {p for p in set(worker) - claimed_worker
                  if not (p.startswith('.deleted/') and _digest(worker[p]) and
                          _digest(worker[p]) == _digest(archive.get(p)))}
    if unexpected:
        raise SyncError(f'Untracked working file needs reconciliation: {sorted(unexpected)[0]!r}')
    if removals & {write.destination for write in writes}:
        raise SyncError('Conflicting archive destinations in active sync')
    return ActivePlan(tuple(writes), tuple(uploads), tuple(sorted(removals)), updated)
