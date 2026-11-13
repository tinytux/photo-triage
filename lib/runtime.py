"""Python lifecycle operations shared by local and managed year workers."""
from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess

import sync_metadata
from checkpoints import Checkpoints, _outside_storage, safe_recovery_path
from docker_stack import DockerStack, require_year
from immich_api import ImmichClient
from immich_trash import collect_trash
from source_sync import SyncError, atomic_json, describe, read_json
from trash_preservation import TrashPreserver


class YearRuntime:
    def __init__(self, settings, year: str, *, stack_factory=DockerStack, api_factory=ImmichClient):
        self.settings, self.year = settings, require_year(year)
        self.tool_dir = Path(settings.tool_dir).resolve()
        self.snapshots = self.tool_dir / 'snapshots'
        self.stacks = self.tool_dir / 'stacks'
        self.stack = stack_factory(self.tool_dir, year, bind_address=settings.bind_address,
                                   version=settings.immich_version)
        self.api = api_factory(f'http://localhost:{year}', settings.admin_email, settings.admin_password,
                               timeout=settings.favorite_sync_timeout)
        self.checkpoints = Checkpoints(self.snapshots, self.stacks / year)
        self.trash = TrashPreserver(self.checkpoints, self._mark_unfinished)
        self.workflow = self.snapshots / year / '.workflow.json'
        self.model_cache_volume = 'immich-ml-model-cache'

    @contextlib.contextmanager
    def locked(self):
        directory = self.snapshots / self.year
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / '.workflow.lock').open('a') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SyncError(f'Another operation is working on {self.year}') from None
            yield self

    def _metadata(self):
        state = read_json(self.workflow, {})
        if (not isinstance(state, dict) or (self.workflow.exists() and not isinstance(state.get('photoPath'), str)) or
                ('photoPath' in state and not isinstance(state['photoPath'], str)) or
                ('finished' in state and not isinstance(state['finished'], bool))):
            raise SyncError(f'Cannot read saved state for {self.year}')
        return state

    def remember(self, path: Path, finished=None):
        path = Path(path).resolve(strict=True)
        state = self._metadata()
        if state.get('photoPath') and state['photoPath'] != str(path):
            raise SyncError(f'{self.year} already belongs to {state["photoPath"]!r}')
        state['photoPath'] = str(path)
        state['finished'] = state.get('finished', False) if finished is None else bool(finished)
        atomic_json(self.workflow, state)

    def _mark_unfinished(self, year, path):
        if year != self.year:
            raise SyncError('Incorrect review year')
        self.remember(path, False)

    def photo_path(self, root: Path | None = None):
        state = self._metadata()
        saved = state.get('photoPath')
        if self.stack.env_file.exists():
            actual = self.stack.photo_path()
            if saved and saved != str(actual):
                raise SyncError('Archive path differs from the retained stack configuration')
            path = actual
        elif saved:
            path = Path(saved)
        elif root is not None:
            path = Path(root) / self.year
        else:
            raise SyncError(f'No saved archive path for {self.year}')
        if root is not None and (Path(root) / self.year).resolve() != path.resolve():
            raise SyncError('The requested archive differs from the saved year')
        if not path.is_dir():
            raise SyncError(f'Archive folder is unavailable: {path}')
        return path.resolve(strict=True)

    def _check_tools(self):
        for name in ('docker', 'rsync'):
            if not shutil.which(name):
                raise SyncError(f'Missing required tool: {name}')
        for command in (['docker', 'compose', 'version'], ['docker', 'info']):
            try:
                subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.CalledProcessError) as exc:
                raise SyncError('Cannot reach Docker and its Compose plugin') from exc

    def _port_in_use(self):
        inspected = False
        for table in ('/proc/net/tcp', '/proc/net/tcp6'):
            try:
                lines = Path(table).read_text().splitlines()[1:]
            except OSError:
                continue
            inspected = True
            for line in lines:
                fields = line.split()
                if len(fields) >= 4 and fields[3] == '0A':
                    try:
                        if int(fields[1].rsplit(':', 1)[1], 16) == int(self.year):
                            return True
                    except (ValueError, IndexError):
                        raise SyncError('Cannot verify listening TCP ports') from None
        if not inspected:
            raise SyncError('Cannot inspect listening TCP ports')
        return False

    def _owns_port(self):
        return any(item.get('Service') == 'immich-server' and item.get('State') in ('running', 'restarting') and
                   any(p.get('PublishedPort') == int(self.year) and p.get('TargetPort') == 2283 and
                       p.get('Protocol') == 'tcp' for p in item.get('Publishers', []) if isinstance(p, dict))
                   for item in self.stack.containers())

    def _preflight(self, path: Path):
        self._check_tools()
        if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
            raise SyncError(f'Archive folder must be readable and writable: {path}')
        _outside_storage(path, self.snapshots, self.stacks / self.year)
        for target in (self.tool_dir, self.stack.directory, self.stack.directory / 'upload',
                       self.snapshots / self.year):
            existing = target
            while not existing.exists() and not existing.is_symlink() and existing != existing.parent:
                existing = existing.parent
            if not existing.is_dir() or not os.access(existing, os.W_OK | os.X_OK):
                raise SyncError(f'Storage is not writable: {existing}')
        database = self.stack.directory / 'pgdata'
        if database.is_symlink() or (database.exists() and not database.is_dir()):
            raise SyncError('Database storage must be a directory, not a symlink')
        storage = self.snapshots if self.snapshots.exists() else self.tool_dir
        if shutil.disk_usage(storage).free <= 0:
            raise SyncError('Snapshot storage has no free space')
        if self._port_in_use() and not self._owns_port():
            raise SyncError(f'Port {self.year} is already in use')
        if self.trash.pending(self.year):
            raise SyncError('Finish the interrupted Trash move before starting')

    def start(self, root: Path):
        path = self.photo_path(root)
        self._preflight(path)
        configured = self.stack.directory / '.configured'
        reusable = configured.exists() and self.stack.healthy()
        if reusable:
            try:
                self.api.login()
                self.api.library(self.year)
                preferences = self.api.call('GET', 'users/me/preferences')
                reusable = preferences.get('ratings', {}).get('enabled') is True and preferences.get('tags', {}).get('enabled') is True
            except (SyncError, AttributeError):
                reusable = False
        if not reusable:
            activity = self.stack.activity()
            if activity == 'unavailable':
                raise SyncError('Cannot inspect the existing stack')
            if activity == 'active':
                self.stack.stop()
                if self.stack.activity() != 'inactive':
                    raise SyncError('Cannot verify that the stack is paused')
            self.stack.create_environment(path)
            self.remember(path)
            self.checkpoints.take(self.year, path)
            exists = subprocess.run(['docker', 'volume', 'inspect', self.model_cache_volume],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if exists.returncode:
                subprocess.run(['docker', 'volume', 'create', self.model_cache_volume], check=True, stdout=subprocess.DEVNULL)
            configured.unlink(missing_ok=True)
            self.stack.start()
            self.api.wait_for_server()
            self.api.configure_library(self.year, name=self.settings.admin_name)
            configured.touch()
        if self.api.token is None:
            self.api.login()
        self.api.ensure_safety(self.year)
        self.refresh_metadata()
        self.api.synchronize_favorites(self.year, self.stack.directory / '.favorite-assets.json', export=False)
        self.remember(path, False)
        return f'http://{self.settings.web_host}:{self.year}'

    def stop(self):
        self.stack.stop()

    def status(self):
        activity = self.stack.activity()
        if activity == 'unavailable':
            return 'Unavailable'
        if activity == 'active':
            return 'Running'
        state = self._metadata()
        if state.get('finished'):
            return 'Finished'
        if self.stack.env_file.exists() or self.checkpoints.list(self.year):
            return 'Paused'
        return 'New'

    def refresh_metadata(self):
        file = self.snapshots / self.year / '.sync-refresh.json'
        plan = read_json(file, {})
        if not isinstance(plan, dict):
            raise SyncError('Cannot read the pending metadata refresh')
        if not plan:
            return
        api = self.api

        class Adapter:
            def call(self, method, endpoint, data=None):
                return api.call(method, endpoint, data)

            def wait(self):
                return api.wait_for_jobs()

            def assets(self, year):
                library = api.library(year)['id']
                result = {a['originalPath']: a for a in api.assets(library) if isinstance(a.get('originalPath'), str)}
                identities = {a['id'] for a in result.values()}
                linked = {a['livePhotoVideoId'] for a in result.values() if a.get('livePhotoVideoId')} - identities
                for identity in linked:
                    asset = api.call('GET', 'assets/' + identity)
                    if asset.get('libraryId') == library and asset.get('originalPath', '').startswith(f'/import/{year}/'):
                        result[asset['originalPath']] = asset
                return result

        state = read_json(self.stack.directory / '.favorite-assets.json', {})
        if not isinstance(state, dict) or not isinstance(state.get('assets', {}), dict):
            raise SyncError('Cannot read favorites initialization state')
        sync_metadata.refresh(self.year, file, api=Adapter(), initialized=set(state.get('assets', {})))

    def _collect_and_stop(self, path: Path):
        activity = self.stack.activity()
        if activity == 'unavailable':
            raise SyncError('Cannot inspect the review stack')
        try:
            if activity == 'inactive':
                self.stack.start()
                self.api.wait_for_server()
            self.api.login()
            self.api.ensure_safety(self.year)
            self.api.synchronize_favorites(self.year, self.stack.directory / '.favorite-assets.json')
            return collect_trash(self.api, self.year, path, already_preserved=self._already_preserved)
        finally:
            self.stack.stop()

    def _already_preserved(self, relative):
        directory = self.snapshots / self.year
        for file in (directory / '.trash-moves').glob('*.json'):
            manifest = read_json(file)
            if isinstance(manifest, dict) and any(
                    isinstance(entry, dict) and entry.get('source') == relative and
                    entry.get('action') == 'move' and entry.get('done') is True
                    for entry in manifest.get('entries', [])):
                return True
        retired = read_json(directory / '.sync-retired.json', {})
        entry = retired.get(relative, {}) if isinstance(retired, dict) else {}
        transaction, digest = entry.get('transaction', ''), entry.get('sha256', '')
        if not isinstance(transaction, str) or not re.fullmatch(r'[0-9a-f]{32}', transaction):
            return False
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            return False
        storage = directory / '.sync-files'
        journal = read_json(storage / 'transactions' / f'{transaction}.json', {})
        checkpoint = storage / 'checkpoints' / transaction
        if not isinstance(journal, dict) or journal.get('complete') is not True or not checkpoint.is_dir():
            return False
        backup = safe_recovery_path(checkpoint.resolve(), relative)
        return backup.is_file() and describe(backup)['sha256'] == digest

    def prepare(self, root: Path):
        root = Path(root).resolve(strict=True)
        if not root.is_dir():
            raise SyncError(f'Working root is unavailable: {root}')
        path = (root / self.year).resolve()
        if self.workflow.exists() and not path.is_dir():
            raise SyncError(f'The saved working year is unavailable: {path}')
        path.mkdir(parents=True, exist_ok=True)
        self.remember(path, False)
        pending = self.trash.pending(self.year)
        if pending:
            if self.stack.activity() != 'inactive':
                raise SyncError('Pause the year before resuming Trash preservation')
            plan = read_json(pending)
        elif self.stack.env_file.exists():
            refresh = read_json(self.snapshots / self.year / '.sync-refresh.json', {})
            if refresh:
                self.start(root)
            plan = self._collect_and_stop(path)
        else:
            plan = {'version': 1, 'photoPath': str(path), 'complete': False, 'entries': []}
        if self.stack.activity() != 'inactive':
            raise SyncError('Cannot verify that the review stack is paused')
        self.trash.apply(self.year, path, plan, pending)
        return 'Working metadata and Trash are preserved; publication is still pending.'

    def destroy(self):
        path = self.photo_path()
        _outside_storage(path, self.snapshots, self.stacks / self.year)
        self.remember(path)
        if not self.stack.env_file.is_file():
            return
        database = self.stack.directory / 'pgdata'
        if database.is_symlink():
            raise SyncError('Database storage must not be a symlink')
        if database.exists() and self.stack.database_path().resolve() != database.resolve():
            raise SyncError('Database storage differs from the stack directory')
        self.stack.compose('down', '-v')
        if database.exists() and not os.access(database, os.R_OK | os.W_OK | os.X_OK):
            self.stack.compose('run', '-T', '--rm', '--no-deps', '--user', '0', '--entrypoint', 'chown',
                               'database', '-hR', f'{os.getuid()}:{os.getgid()}', '/var/lib/postgresql/data')
            self.stack.compose('down', '-v')
        shutil.rmtree(self.stack.directory)

    def commit(self, *, cleanup=False):
        if self.stack.activity() != 'inactive':
            raise SyncError('Cannot finish while the review stack is running')
        if cleanup:
            self.destroy()
        self.remember(self.photo_path(), True)
        return f'{self.year} is finished and published.'

    def finish(self, *, confirmed=False):
        if not confirmed:
            raise SyncError('Finishing requires confirmation')
        path = self.photo_path()
        activity = self.stack.activity()
        if activity == 'unavailable':
            raise SyncError('Cannot inspect the review stack')
        pending = self.trash.pending(self.year)
        if pending:
            if activity != 'inactive':
                raise SyncError('Pause the year before resuming Trash preservation')
            plan = read_json(pending)
        else:
            plan = self._collect_and_stop(path)
        if self.stack.activity() != 'inactive':
            raise SyncError('Cannot verify that the review stack is paused')
        self.trash.apply(self.year, path, plan, pending)
        self.remember(path, True)
        return plan
