"""Durable per-year review-location handoff state."""
from __future__ import annotations

import contextlib
import copy
import fcntl
from pathlib import Path
import re

from source_sync import SyncError, atomic_json, read_json


class ReviewLocations:
    """Caller holds ``locked()`` across each operation and its state update."""

    def __init__(self, directory: Path, *, local_working_root: Path | None = None):
        self.directory = Path(directory)
        self.local_working_root = str(Path(local_working_root).resolve()) if local_working_root is not None else None
        self.file = self.directory / '.review-locations.json'
        self._locked = False
        self.state = None

    @contextlib.contextmanager
    def locked(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / '.review-locations.lock').open('a') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SyncError('Another review location operation is in progress') from None
            state = read_json(self.file, {'version': 1, 'years': {}})
            if (not isinstance(state, dict) or state.get('version') != 1 or
                    not isinstance(state.get('years'), dict)):
                raise SyncError('Invalid review location state')
            if (self.local_working_root is not None and state.get('local_working_root') is not None and
                    state['local_working_root'] != self.local_working_root):
                raise SyncError('Local working storage differs from the saved review location state')
            if self.local_working_root is not None:
                state['local_working_root'] = self.local_working_root
            self._locked, self.state = True, state
            try:
                yield self
            finally:
                self._locked, self.state = False, None

    def _check(self, year: str):
        if not self._locked:
            raise SyncError('Review location state must be locked')
        if not isinstance(year, str) or not re.fullmatch(r'[0-9]{4}', year):
            raise SyncError('Expected a four-digit year')
        entry = self.state['years'].get(year)
        if entry is not None and (not isinstance(entry, dict) or entry.get('location') not in ('local', 'remote') or
                                  entry.get('phase') not in ('starting', 'active', 'paused', 'finished')):
            raise SyncError(f'Invalid review location state for {year}')
        return entry

    def status(self, year: str):
        return copy.deepcopy(self._check(year))

    def begin(self, year: str, location: str, *, pending=False):
        previous = self._check(year)
        if location not in ('local', 'remote'):
            raise SyncError('Choose local or remote review')
        if pending:
            raise SyncError(f'{year} has a pending synchronization; recover it first')
        if previous and previous['location'] != location and previous['phase'] != 'finished':
            raise SyncError(f'Finish and publish the {previous["location"]} review before switching locations')
        seeded = bool(previous and previous['location'] == location and
                      previous['phase'] == 'starting' and previous.get('seeded'))
        self.state['years'][year] = {'location': location, 'phase': 'starting', 'seeded': seeded}
        atomic_json(self.file, self.state)

    def mark_seeded(self, year: str):
        previous = self._check(year)
        if previous is None or previous['phase'] != 'starting':
            raise SyncError('No location handoff is starting')
        previous['seeded'] = True
        atomic_json(self.file, self.state)

    def set_phase(self, year: str, phase: str, *, published=False):
        previous = self._check(year)
        if previous is None:
            raise SyncError(f'No review location is recorded for {year}')
        if phase not in ('active', 'paused', 'finished'):
            raise SyncError('Invalid review phase')
        if phase == 'finished' and not published:
            raise SyncError('A location handoff requires successful publication')
        previous['phase'] = phase
        previous.pop('seeded', None)
        atomic_json(self.file, self.state)
