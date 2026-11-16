"""Python worker implementation for managed source synchronization."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import uuid

from handoff import Handoff
from runtime import YearRuntime
from settings import load_settings
from source_sync import SyncError, atomic_json, read_json
from sync_coordinator import Worker
from source_albums import synchronize as synchronize_albums


class PythonWorker(Worker):
    def __init__(self, root, tool, year, readonly=False, *, location='local', runtime_factory=YearRuntime):
        super().__init__(root, tool, year, readonly)
        if location not in ('local', 'remote'):
            raise SyncError('Invalid worker location')
        settings = load_settings(Path(tool))
        settings = replace(settings, bind_address='127.0.0.1' if location == 'local' else '0.0.0.0',
                           web_host='localhost' if location == 'local' else settings.web_host)
        self.runtime = runtime_factory(settings, year)

    def _handoff(self):
        self.root.mkdir(parents=True, exist_ok=True)
        stacks = self.tool / 'stacks'
        stacks.mkdir(parents=True, exist_ok=True)
        return Handoff(self.year, None, self.root, stacks, self.year_state / '.handoff',
                       stack_inactive=lambda: self.runtime.stack.activity() == 'inactive')

    def dispatch(self, request):
        method = request.get('method')
        if method == 'source-albums':
            if self.readonly:
                raise SyncError('Read-only worker refuses album changes')
            if self.runtime.stack.activity() != 'active':
                raise SyncError('Start the year before synchronizing albums')
            return synchronize_albums(self.runtime.api, self.year, request.get('paths'),
                                      request.get('complete') is True,
                                      self.year_state / '.source-albums.json')
        if method == 'handoff-status':
            return read_json(self.year_state / '.handoff' / f'{self.year}.handoff.pending.json')
        if method in ('handoff-stage', 'handoff-resume'):
            if self.readonly:
                raise SyncError('Read-only worker refuses handoff mutations')
            if self.managed_file.exists():
                marker = read_json(self.managed_file, {})
                if not isinstance(marker, dict) or marker.get('applying'):
                    raise SyncError('A worker transaction is pending')
            if self.runtime.trash.pending(self.year):
                raise SyncError('Finish the interrupted Trash move before switching locations')
            handoff = self._handoff()
            if method == 'handoff-stage':
                files = request.get('files')
                if not isinstance(files, dict):
                    raise SyncError('Expected a published inventory')
                handoff.prepare_from_store(self.store, files)
                return None
            result = handoff.resume()
            working = Path(result['working']).resolve(strict=True)
            if working != (self.root / self.year).resolve(strict=True):
                raise SyncError('Verified handoff returned an unexpected working path')
            previous = self.runtime._metadata()
            if previous:
                history = self.year_state / '.handoff-history' / (uuid.uuid4().hex + '.json')
                atomic_json(history, {'workflow': previous})
            state = dict(previous, photoPath=str(working), finished=True)
            atomic_json(self.runtime.workflow, state)
            marker = read_json(self.managed_file, {})
            atomic_json(self.managed_file, dict(marker, published=True))
            return {key: str(value) if value is not None else None for key, value in result.items()}
        return super().dispatch(request)

    def action(self, function, *args):
        runtime, year = self.runtime, self.year
        if function == 'stack_activity':
            return runtime.stack.activity()
        if function == 'sync_prepare_year':
            return runtime.prepare(Path(args[0]))
        if function == 'sync_commit_year':
            return runtime.commit(cleanup=bool(args and args[0] == '--cleanup'))
        if function == 'cmd_start':
            if len(args) != 2 or args[0] != '--root':
                raise SyncError('Starting a worker requires its configured working root')
            return runtime.start(Path(args[1]))
        if function == 'cmd_stop':
            runtime.stop()
            return f'{year} is paused.'
        if function == 'cmd_status':
            return f'Workflow: {runtime.status()}'
        if function == 'cmd_review':
            selection = '--session' if args and args[0] == '--session' else args[0] if args else '--baseline'
            checkpoint = runtime.checkpoints.select(year, selection)
            changes = runtime.checkpoints.changes(runtime.photo_path(), checkpoint)
            return '\n'.join(f'{kind.title()}: {len(paths)}\n' + '\n'.join(f'  {p!r}' for p in paths)
                             for kind, paths in changes.items())
        if function == 'cmd_snapshot':
            path = runtime.photo_path()
            runtime.remember(path)
            return str(runtime.checkpoints.take(year, path))
        if function == 'cmd_snapshots':
            return '\n'.join(str(path) for path in runtime.checkpoints.list(year))
        if function == 'cmd_restore':
            if runtime.stack.activity() != 'inactive':
                raise SyncError('Pause the year before restoring')
            args = list(args)
            selection, overwrite, yes = '--baseline', False, False
            while args and args[0] != '--':
                option = args.pop(0)
                if option == '--snapshot' and args:
                    selection = args.pop(0)
                elif option == '--overwrite':
                    overwrite = True
                elif option == '--yes':
                    yes = True
                else:
                    raise SyncError(f'Invalid restore option: {option}')
            if not yes or not args or args.pop(0) != '--' or not args:
                raise SyncError('Restore requires confirmation and explicit file paths')
            path = runtime.photo_path()
            checkpoint = runtime.checkpoints.select(year, selection)
            recovery = runtime.checkpoints.restore(year, path, checkpoint, args, overwrite=overwrite,
                                                   on_checkpoint=lambda: runtime.remember(path, False))
            return f'Files restored. Recovery checkpoint: {recovery}'
        if function == 'cmd_rescan':
            runtime.api.login()
            runtime.stack.scan(runtime.api)
            return 'Import scan queued.'
        if function == 'cmd_sync_favorites':
            if runtime.stack.activity() != 'active':
                raise SyncError('Start the year before synchronizing favorites')
            runtime.api.login()
            runtime.api.synchronize_favorites(year, runtime.stack.directory / '.favorite-assets.json')
            return 'Favorites synchronized.'
        if function == 'cmd_down':
            runtime.stack.compose('down')
            return f'{year} containers removed; data retained.'
        if function == 'cmd_logs':
            return runtime.stack.compose('logs', '--tail', '200', *args, capture=True)
        raise SyncError(f'Unsupported worker action: {function}')
