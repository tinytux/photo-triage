"""Preserve Immich Trash with recoverable, version-one journal files."""
from __future__ import annotations

import contextlib
import copy
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

from checkpoints import Checkpoints, safe_recovery_path
from source_sync import SyncError, atomic_json, describe, read_json


def validate_manifest(plan: dict, root: Path) -> None:
    if (not isinstance(plan, dict) or plan.get('version') != 1 or plan.get('photoPath') != str(root) or
            not isinstance(plan.get('complete'), bool) or not isinstance(plan.get('entries'), list)):
        raise SyncError('Invalid Trash preservation manifest')
    seen = set()
    for entry in plan['entries']:
        if not isinstance(entry, dict):
            raise SyncError('Invalid Trash preservation entry')
        source, destination, action = entry.get('source'), entry.get('destination'), entry.get('action')
        if (not isinstance(source, str) or not source or '\x00' in source or
                '.deleted' in source.split('/') or destination != '.deleted/' + source or
                action not in ('move', 'copy') or not isinstance(entry.get('done'), bool) or source in seen):
            raise SyncError('Invalid Trash preservation entry')
        safe_recovery_path(root, source)
        safe_recovery_path(root, destination)
        seen.add(source)


class TrashPreserver:
    def __init__(self, checkpoints: Checkpoints, remember_year=None):
        self.checkpoints = checkpoints
        self.remember_year = remember_year or (lambda year, root: None)

    def pending(self, year: str) -> Path | None:
        directory = self.checkpoints.snapshots / year / '.trash-moves'
        pending = []
        for file in sorted(directory.glob('*.json')):
            state = read_json(file)
            if (not isinstance(state, dict) or state.get('version') != 1 or
                    not isinstance(state.get('complete'), bool)):
                raise SyncError(f'Invalid Trash move manifest: {file}')
            if not state['complete']:
                pending.append(file)
        if len(pending) > 1:
            raise SyncError('Multiple unfinished Trash moves; inspect the retained manifests')
        return pending[0] if pending else None

    def apply(self, year: str, root: Path, plan: dict, manifest: Path | None = None) -> Path | None:
        root = Path(root).resolve(strict=True)
        state = copy.deepcopy(plan)
        validate_manifest(state, root)
        if not state['entries']:
            return None
        if manifest is not None:
            checkpoint = state.get('checkpoint')
            if not isinstance(checkpoint, str) or not Path(checkpoint).is_dir() or Path(checkpoint).is_symlink():
                raise SyncError('Interrupted Trash recovery checkpoint is missing')
        for entry in state['entries']:
            source = safe_recovery_path(root, entry['source'])
            destination = safe_recovery_path(root, entry['destination'])
            if manifest is None:
                if not source.is_file() or destination.exists():
                    raise SyncError(f'Missing source or Trash destination collision: {entry["source"]!r}')
                entry['digest'] = describe(source)['sha256']
            elif not isinstance(entry.get('digest'), str) or not re.fullmatch(r'[0-9a-f]{64}', entry['digest']):
                raise SyncError('Invalid Trash recovery digest')
        if manifest is None:
            checkpoint = self.checkpoints.take(year, root)
            state['checkpoint'] = str(checkpoint)
            directory = self.checkpoints.snapshots / year / '.trash-moves'
            directory.mkdir(parents=True, exist_ok=True)
            manifest = directory / f'finish.{uuid.uuid4().hex}.json'
            atomic_json(manifest, state)
        self.remember_year(year, root)
        for entry in state['entries']:
            if entry['done']:
                destination = safe_recovery_path(root, entry['destination'])
                if not destination.is_file() or describe(destination)['sha256'] != entry['digest']:
                    raise SyncError(f'Completed Trash destination changed: {entry["destination"]!r}')
                continue
            source = safe_recovery_path(root, entry['source'])
            destination = safe_recovery_path(root, entry['destination'])
            digest = entry['digest']
            if destination.exists():
                if not destination.is_file() or describe(destination)['sha256'] != digest:
                    raise SyncError(f'Trash destination differs from the recorded file: {entry["destination"]!r}')
            else:
                if not source.is_file() or describe(source)['sha256'] != digest:
                    raise SyncError(f'Trash source changed or disappeared: {entry["source"]!r}')
                destination.parent.mkdir(parents=True, exist_ok=True)
                safe_recovery_path(root, entry['destination'])
                fd, temporary = tempfile.mkstemp(prefix='.photo-triage-trash.', dir=destination.parent)
                os.close(fd)
                try:
                    shutil.copy2(source, temporary, follow_symlinks=False)
                    if describe(temporary)['sha256'] != digest:
                        raise SyncError(f'Cannot verify Trash copy: {entry["source"]!r}')
                    os.link(temporary, destination, follow_symlinks=False)
                finally:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(temporary)
            if entry['action'] == 'move' and source.exists():
                if not source.is_file() or describe(source)['sha256'] != digest:
                    raise SyncError(f'Trash source changed: {entry["source"]!r}')
                source.unlink()
            entry['done'] = True
            atomic_json(manifest, state)
        state['complete'] = True
        atomic_json(manifest, state)
        return manifest
