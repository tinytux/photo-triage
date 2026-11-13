"""Prepare a fresh review copy while retaining an earlier working generation."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid

from source_sync import LocalStore, SyncError, atomic_json, fsync_dir, inventory, read_json, same_entry, safe_path


def _rename_new(source: Path, destination: Path):
    """Linux atomic directory rename which can never overwrite a destination."""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, 'renameat2', None)
    if rename is None:
        raise SyncError('Atomic no-overwrite directory rename is unavailable')
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))
    fsync_dir(source.parent)
    if destination.parent != source.parent:
        fsync_dir(destination.parent)


def _equal(left, right):
    return left.keys() == right.keys() and all(same_entry(left[path], right[path]) for path in left)


class Handoff:
    """Caller holds the coordinator and year locks for the entire operation."""

    def __init__(self, year, archive, working_root, stacks_root, state_root, *, stack_inactive):
        if not isinstance(year, str) or not re.fullmatch(r'[0-9]{4}', year):
            raise SyncError('Expected a four-digit year')
        self.year = year
        self.archive = Path(archive).resolve(strict=True) if archive is not None else None
        self.working_root = Path(working_root).resolve(strict=True)
        self.stacks_root = Path(stacks_root).resolve(strict=True)
        self.state_root = Path(state_root).resolve()
        self.stack_inactive = stack_inactive
        for other in (self.working_root, self.stacks_root):
            if (other == Path('/') or self.archive is not None and
                    (self.archive == other or self.archive in other.parents or other in self.archive.parents)):
                raise SyncError('Published archive overlaps review storage')
        self.journal = self.state_root / f'{year}.handoff.pending.json'

    def prepare(self, expected: dict):
        if self.archive is None:
            raise SyncError('A local archive is required for direct handoff preparation')
        if self.journal.exists():
            raise SyncError('A location handoff is pending; resume it first')
        if not self.stack_inactive():
            raise SyncError('The destination year must be stopped before switching locations')
        current = inventory(self.archive)
        if not _equal(expected, current):
            raise SyncError('Published archive differs from its saved state')
        transaction = uuid.uuid4().hex
        stage_name = f'.photo-triage-handoff-{transaction}'
        stage = safe_path(self.working_root, stage_name)
        stage.mkdir(mode=0o700)
        try:
            subprocess.run(['rsync', '-a', '--exclude=.photo-triage-copy-*', '--',
                            str(self.archive) + '/', str(stage) + '/'], check=True)
            if not _equal(current, inventory(stage)) or not _equal(current, inventory(self.archive)):
                raise SyncError('The staged working copy or published archive failed verification')
            self._record_stage(transaction, stage_name, current)
        except BaseException:
            if not self.journal.exists() and stage.exists():
                shutil.rmtree(stage)
            raise

    def prepare_from_store(self, store: LocalStore, expected: dict):
        """Stage verified uploads when the published archive is on another host."""
        if self.archive is not None:
            raise SyncError('Use direct handoff preparation for a local archive')
        if self.journal.exists():
            raise SyncError('A location handoff is pending; resume it first')
        if not self.stack_inactive():
            raise SyncError('The destination year must be stopped before switching locations')
        transaction = uuid.uuid4().hex
        stage_name = f'.photo-triage-handoff-{transaction}'
        stage = safe_path(self.working_root, stage_name)
        stage.mkdir(mode=0o700)
        try:
            staged = LocalStore(stage, store.state)
            for path, entry in sorted(expected.items()):
                staged.copy_blob(path, entry)
            if not _equal(expected, inventory(stage)):
                raise SyncError('The staged working copy failed verification')
            self._record_stage(transaction, stage_name, expected)
        except BaseException:
            if not self.journal.exists() and stage.exists():
                shutil.rmtree(stage)
            raise

    def _record_stage(self, transaction, stage_name, expected):
        working = safe_path(self.working_root, self.year)
        stack = safe_path(self.stacks_root, self.year)
        if working.is_symlink() or stack.is_symlink():
            raise SyncError('Review storage must not be a symlink')
        data = {'version': 1, 'year': self.year, 'id': transaction, 'stage': stage_name,
                'working_existed': working.exists(), 'stack_existed': stack.exists(),
                'archive': expected, 'phase': 'prepared'}
        atomic_json(self.journal, data)

    def resume(self):
        data = read_json(self.journal)
        if (not isinstance(data, dict) or data.get('version') != 1 or data.get('year') != self.year or
                not re.fullmatch(r'[0-9a-f]{32}', data.get('id', '')) or
                data.get('stage') != '.photo-triage-handoff-' + data['id'] or
                not isinstance(data.get('archive'), dict) or
                not isinstance(data.get('working_existed'), bool) or not isinstance(data.get('stack_existed'), bool)):
            raise SyncError('Invalid location handoff journal')
        if not self.stack_inactive():
            raise SyncError('The destination year must be stopped before switching locations')
        if self.archive is not None and not _equal(data['archive'], inventory(self.archive)):
            raise SyncError('Published archive changed during location handoff')
        transaction = data['id']
        stage = safe_path(self.working_root, data['stage'])
        working = safe_path(self.working_root, self.year)
        stack = safe_path(self.stacks_root, self.year)
        old_working = safe_path(self.working_root, f'.photo-triage-retired/{self.year}/{transaction}')
        old_stack = safe_path(self.stacks_root, f'.photo-triage-retired/{self.year}/{transaction}')
        for source, backup, existed in ((stack, old_stack, data['stack_existed']),
                                        (working, old_working, data['working_existed'])):
            if existed and not backup.exists():
                if not source.is_dir() or source.is_symlink():
                    raise SyncError(f'Previous review data is unavailable: {source}')
                backup.parent.mkdir(parents=True, exist_ok=True)
                safe_path(backup.parent, backup.name)
                _rename_new(source, backup)
            elif not existed and backup.exists():
                raise SyncError(f'Unexpected retained review data: {backup}')
            if source == stack and source.exists():
                raise SyncError(f'Destination stack appeared during handoff: {stack}')
        if stage.exists():
            if working.exists() or working.is_symlink():
                raise SyncError(f'Working destination appeared during handoff: {working}')
            if not _equal(data['archive'], inventory(stage)):
                raise SyncError('Staged working copy changed during handoff')
            _rename_new(stage, working)
        if not working.is_dir() or not _equal(data['archive'], inventory(working)):
            raise SyncError('Restored working copy failed verification')
        self.journal.unlink()
        fsync_dir(self.journal.parent)
        return {'working': working, 'previous_working': old_working if data['working_existed'] else None,
                'previous_stack': old_stack if data['stack_existed'] else None}
