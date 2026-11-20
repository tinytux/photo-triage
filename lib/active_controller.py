"""Coordinate a guarded active-sync transaction over an abstract worker."""
from __future__ import annotations

import json
import fcntl
from pathlib import Path
import subprocess
import sys
import threading
import time

from active_sync import baseline_from_entities, plan_active_sync
from active_transaction import ActiveTransaction
from recreate_worker import Proxmox, equal_contents
from source_sync import SyncError, atomic_json, inventory, read_json
from sync_guard_service import control_directory, launch, main as guard_service_main


class RemoteGuard:
    def __init__(self, remote, year, transaction):
        self.remote, self.year, self.transaction = remote, year, transaction
        self.host = Proxmox(remote)
        self.tool = Path(remote['tool_root'])
        self.user = remote.get('user', 'photo-triage')

    def start(self):
        launch(self.host, self.tool, self.user, self.year, self.transaction)

    def _command(self, action, *args):
        program = str(self.tool / 'lib' / 'sync_guard_service.py')
        return self.host.container('runuser', '-u', self.user, '--', 'python3', '-B', program,
                                   '--tool', str(self.tool), '--year', self.year,
                                   '--transaction', self.transaction, '--location', 'remote', action, *args)

    def heartbeat(self, sequence):
        self._command('heartbeat', '--sequence', str(sequence))

    def release(self, committed):
        self._command('commit' if committed else 'cancel')

    def read(self, name):
        try:
            return json.loads(self._command(name))
        except (ValueError, TypeError) as exc:
            raise SyncError(f'Invalid remote sync {name}') from exc

    def wait(self, expected, *, timeout=1900):
        return _wait_for_guard(self, expected, timeout=timeout)


def _wait_for_guard(guard, expected, *, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = guard.read('status')
        phase = status.get('phase') if isinstance(status, dict) else None
        if phase == expected:
            return
        if phase in ('conflict', 'interrupted', 'restart_failed', 'failed'):
            raise SyncError(f"Sync {phase}: {status.get('error', 'retry or inspect the worker')}")
        if phase not in ('starting', 'preparing', 'stopping', 'paused', 'restarting'):
            raise SyncError(f'Unexpected sync status: {phase!r}')
        time.sleep(2)
    raise SyncError('Timed out waiting for the sync guard')


class LocalGuard:
    """Detached local guard; a later invocation can recover after a reboot."""

    def __init__(self, tool, year, transaction):
        self.tool, self.year, self.transaction = Path(tool).resolve(), year, transaction
        self.directory = control_directory(self.tool, year, transaction)

    def recover_interrupted(self):
        """Recover a guard interrupted by laptop shutdown before starting another."""
        parent = self.directory.parent
        if not parent.exists():
            return
        with (parent / '.guard.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SyncError('A local synchronization is still running; retry after it finishes') from None
            for status in sorted(parent.glob('*/status.json')):
                state = read_json(status, {})
                if not isinstance(state, dict):
                    raise SyncError(f'Invalid local sync guard state: {status}')
                if state.get('phase') not in ('stopping', 'paused', 'restarting', 'restart_failed'):
                    continue
                transaction = status.parent.name
                control_directory(self.tool, self.year, transaction)
                guard_service_main(['--tool', str(self.tool), '--year', self.year,
                                    '--transaction', transaction, '--location', 'local', 'recover'])

    def start(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, '-B', str(self.tool / 'lib/sync_guard_service.py'),
                   '--tool', str(self.tool), '--year', self.year, '--transaction', self.transaction,
                   '--location', 'local', 'run']
        with (self.directory / 'guard.log').open('ab') as output:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                            start_new_session=True, close_fds=True)

    def heartbeat(self, sequence):
        atomic_json(self.directory / 'heartbeat.json', {'transaction': self.transaction, 'sequence': sequence})

    def release(self, committed):
        atomic_json(self.directory / 'release.json', {'transaction': self.transaction,
                                                       'result': 'committed' if committed else 'cancelled'})

    def read(self, name):
        if name not in ('status', 'trash', 'versions'):
            raise SyncError('Invalid local sync status request')
        fallback = {'phase': 'starting'} if name == 'status' else None
        result = read_json(self.directory / (name + '.json'), fallback)
        if result is None:
            raise SyncError(f'Local sync {name} is not available yet')
        return result

    def wait(self, expected, *, timeout=1900):
        return _wait_for_guard(self, expected, timeout=timeout)


class ActiveController:
    """Run a guarded file transaction; callers supply worker and source setup."""

    def __init__(self, year, archive, directory, entities, worker_factory, guard, *, sync_state=None,
                 source_digests=None):
        self.year, self.archive, self.directory = year, Path(archive), Path(directory)
        self.entities, self.worker_factory, self.guard = entities, worker_factory, guard
        self.sync_state = sync_state
        self.source_digests = source_digests or {}
        self.transaction = ActiveTransaction(year, self.archive, self.directory)

    def run(self):
        stopped = threading.Event()
        heartbeat_error = []
        launched = released = False
        sequence = 0

        def pulse():
            nonlocal sequence
            while not stopped.is_set():
                try:
                    self.guard.heartbeat(sequence)
                    sequence += 1
                except Exception as exc:
                    heartbeat_error.append(exc)
                    return
                if stopped.wait(5):
                    return

        thread = None
        try:
            # The worker owns the remote year lock throughout the paused file
            # operations. The guard waits for its release before restarting.
            with self.worker_factory() as worker:
                if worker.call('status').get('activity') != 'active':
                    raise SyncError('Start the review before synchronizing')
                self.guard.start()
                launched = True
                thread = threading.Thread(target=pulse, daemon=True)
                thread.start()
                self.guard.wait('paused')
                trash = self.guard.read('trash')
                versions = self.guard.read('versions')
                if not isinstance(trash, dict) or not isinstance(trash.get('entries'), list) or not isinstance(versions, dict):
                    raise SyncError('Invalid remote sync snapshot')
                trashed = {}
                for entry in trash['entries']:
                    if (not isinstance(entry, dict) or not isinstance(entry.get('source'), str) or
                            entry.get('action') not in ('move', 'copy') or entry['source'] in trashed):
                        raise SyncError('Invalid remote Trash snapshot')
                    trashed[entry['source']] = entry['action']
                pending = read_json(self.transaction.journal)
                if pending:
                    if pending.get('trash_snapshot') != trashed or pending.get('asset_versions') != versions:
                        phase = pending.get('phase')
                        current_archive = inventory(self.archive)
                        if phase == 'prepared':
                            current_worker = worker.call('inventory')
                            archive_matches = any(equal_contents(pending.get(key, {}), current_archive)
                                                  for key in ('before_archive', 'after_archive'))
                            worker_matches = any(equal_contents(pending.get(key, {}), current_worker)
                                                 for key in ('before_worker', 'after_worker'))
                            if not archive_matches or not worker_matches:
                                raise SyncError('Immich changed since the interrupted sync; review its pending transaction')
                            self.transaction.resume(worker)
                            current_archive = inventory(self.archive)
                        elif phase != 'applied':
                            raise SyncError('Invalid pending active synchronization phase')
                        if not equal_contents(pending.get('after_archive', {}), current_archive):
                            raise SyncError('Immich changed since the interrupted sync; review its pending transaction')
                        # The current guard confirms Immich recovered. Commit the
                        # applied baseline, then plan the newer edits separately.
                        self.transaction.commit()
                        if self.sync_state is not None:
                            self.sync_state = read_json(self.directory / 'state.json')
                            self.entities = self.sync_state['years'][self.year]['entities']
                        pending = None
                if not pending:
                    before_archive, before_worker = inventory(self.archive), worker.call('inventory')
                    saved = read_json(self.transaction.baseline)
                    if saved is not None and (not isinstance(saved, dict) or saved.get('version') != 1 or
                                              not isinstance(saved.get('files'), dict)):
                        raise SyncError('Invalid active synchronization baseline')
                    baseline = saved['files'] if saved else baseline_from_entities(self.entities)
                    plan = plan_active_sync(before_archive, before_worker, baseline, trashed,
                                            self.source_digests)
                    self.transaction.prepare(plan, before_archive, before_worker,
                                             trash_snapshot=trashed, asset_versions=versions,
                                             sync_state=self.sync_state)
                if heartbeat_error:
                    raise SyncError('Lost the remote sync heartbeat')
                self.transaction.resume(worker)
                if heartbeat_error:
                    raise SyncError('Lost the remote sync heartbeat; transaction remains pending')
            # Closing the worker releases its year lock before the guard starts Immich.
            self.guard.release(True)
            released = True
            self.guard.wait('running')
            self.transaction.commit()
        finally:
            if launched and not released:
                try:
                    self.guard.release(False)
                except Exception:
                    # The remote lease will restart the stack after disconnect.
                    pass
            stopped.set()
            if thread:
                thread.join(timeout=10)
