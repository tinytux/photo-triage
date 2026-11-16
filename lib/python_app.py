"""Guide and direct commands for location-aware Python review workflows."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import os
from pathlib import Path
import shlex
import sys

from dual_coordinator import DualCoordinator
from recreate_worker import Proxmox, recreate
from settings import load_settings
from source_sync import SyncError, atomic_json, read_json
from sync_coordinator import load_config


def _yes(prompt):
    return input(prompt + ' [y/N] ').strip().lower() in ('y', 'yes')


class App:
    def __init__(self, coordinator):
        self.coordinator = coordinator

    def years(self):
        items, _, _ = self.coordinator.scan()
        return sorted({p.name for p in self.coordinator.archive.glob('[0-9][0-9][0-9][0-9]') if p.is_dir()} |
                      set(self.coordinator.state['years']) | {item['year'] for item in items if item['year']})

    def choose_year(self):
        years = self.years()
        while True:
            print('\n' + '\n'.join(f'{index + 1}) {year}' for index, year in enumerate(years)))
            print('0) Back')
            answer = input('Year: ').strip()
            if answer == '0':
                return None
            if answer.isdigit() and 1 <= int(answer) <= len(years):
                return years[int(answer) - 1]
            print('Choose a listed year.')

    def location(self, year):
        with self.coordinator.location_store.locked() as locations:
            current = locations.status(year)
        if current is None:
            raise SyncError('Start this year to choose its review location')
        self.coordinator.choose_location(current['location'])
        return current['location']

    def worker_command(self, year, command, args=None):
        self.location(year)
        with self.coordinator.client_factory(self.coordinator.config, self.coordinator.tool, year) as worker:
            print(worker.call('command', command=command, args=args or []))

    def choose_location(self):
        while True:
            print('1) Local laptop\n2) Remote Proxmox\n0) Back')
            choice = input('Location: ').strip()
            if choice == '0': return None
            if choice == '1': return 'local'
            if choice == '2': return 'remote'

    def recreate_worker(self):
        available = sorted(year for year, state in self.coordinator.state['years'].items() if state.get('finished'))
        print('Published years: ' + ', '.join(available))
        years = input('Years to restore (space separated; Enter cancels): ').split()
        if not years:
            return
        if len(set(years)) != len(years) or any(year not in available for year in years):
            raise SyncError('Choose distinct published years from the list')
        remote = self.coordinator.profile.get('remote')
        if not remote:
            raise SyncError('No Proxmox worker is configured')
        with self.coordinator.location_store.locked() as locations:
            for year in years:
                current = locations.status(year)
                published = self.coordinator.state['years'].get(year, {}).get('finished')
                retrying_unseeded_start = (current and current['phase'] == 'starting' and
                                           not current.get('seeded') and published)
                if current and current['phase'] != 'finished' and not retrying_unseeded_start:
                    raise SyncError(f'Finish and publish {year} before recreating the worker')
            if not _yes(f'Create container {remote["container"]} and restore {", ".join(years)}?'):
                return
            self.coordinator.choose_location('remote')
            print(recreate(self.coordinator, years, proxmox_factory=Proxmox))
            for year in years:
                locations.begin(year, 'remote')
                locations.set_phase(year, 'finished', published=True)

    def guide(self):
        while True:
            print('\n1) Review photos\n2) Publish and recover\n3) Manage the installation\n0) Exit')
            workflow = input('Workflow: ').strip()
            if workflow == '0': return
            if workflow not in ('1', '2', '3'): continue
            while True:
                if workflow == '1':
                    print('\n1) Start/Resume\n2) Open Immich\n3) Pause\n4) Sync changes and new photos\n0) Back')
                elif workflow == '2':
                    print('\n1) Finish and publish\n2) Review changes\n3) Restore files\n4) Advanced\n0) Back')
                else:
                    print('\n1) Inspect year\n2) Recreate remote worker\n3) Advanced\n0) Back')
                action = input('Action: ').strip()
                if action == '0': break
                if action not in (('1', '2', '3', '4') if workflow != '3' else ('1', '2', '3')):
                    continue
                try:
                    if workflow == '3' and action == '2':
                        self.recreate_worker()
                        continue
                    year = self.choose_year()
                    if year is None: continue
                    if workflow == '1' and action == '1':
                        location = self.choose_location()
                        if location: self.coordinator.start_review(year, location, browser=True)
                    elif workflow == '1' and action == '2':
                        self.location(year)
                        self.coordinator.open_browser(year)
                    elif workflow == '1' and action == '3':
                        print(self.coordinator.pause_review(year))
                    elif workflow == '1' and action == '4':
                        if _yes('Ask other reviewers to pause editing during synchronization. Continue?'):
                            self.coordinator.sync_review(year)
                            print('Available changes synced; check any warnings above.')
                    elif workflow == '2' and action == '1':
                        if _yes(f'Finish and publish {year}?'):
                            self.coordinator.finish_review(year)
                    elif workflow == '2' and action == '2':
                        print('1) All changes  2) This session  3) Named checkpoint  0) Back')
                        selection = input('Compare: ').strip()
                        if selection in ('1', '2'):
                            self.worker_command(year, 'review', ['--session'] if selection == '2' else [])
                        elif selection == '3':
                            self.worker_command(year, 'snapshots')
                            name = input('Checkpoint name (Enter cancels): ').strip()
                            if name:
                                self.worker_command(year, 'review', [name])
                    elif workflow == '2' and action == '3':
                        self.worker_command(year, 'snapshots')
                        snapshot = input('Checkpoint name (Enter uses the first): ').strip()
                        paths = shlex.split(input('Relative paths to restore (shell quoted; Enter cancels): '))
                        if paths:
                            overwrite = _yes('Allow replacing existing files after saving a recovery checkpoint?')
                            if _yes(f'Restore {len(paths)} selected files?'):
                                options = (['--snapshot', snapshot] if snapshot else [])
                                options += ['--overwrite'] if overwrite else []
                                self.worker_command(year, 'restore', [*options, '--yes', '--', *paths])
                    elif workflow == '2' and action == '4':
                        self.advanced_publish(year)
                    elif workflow == '3' and action == '1':
                        self.worker_command(year, 'status')
                    elif workflow == '3' and action == '3':
                        self.advanced_manage(year)
                except (SyncError, OSError, ValueError) as exc:
                    print(str(exc), file=sys.stderr)

    def advanced_publish(self, year):
        print('1) Import preview  2) Publication preview  3) Resolve conflicts  4) Unresolved years')
        print('5) Assign a year  6) Finish and clean stack data  0) Back')
        choice = input('Action: ').strip()
        if choice in ('1', '2'):
            self.location(year)
            self.coordinator.synchronize(year, 'import' if choice == '1' else 'publish', dry_run=True)
        elif choice == '3':
            for conflict in read_json(self.coordinator.directory / (year + '.conflicts.json'), []):
                print(conflict)
                if 'versions' in conflict:
                    prefer = input('Keep archive or working version (Enter skips): ').strip()
                    if prefer in ('archive', 'working'):
                        self.coordinator.resolve(year, conflict['id'], prefer)
        elif choice == '4':
            self.coordinator.unresolved()
        elif choice == '5':
            source = input('Source ID: ').strip()
            path = input('Relative source path: ')
            self.coordinator.assign_year(year, source, path)
        elif choice == '6':
            if _yes(f'Finish {year} and remove its temporary Immich data after publication?'):
                self.coordinator.finish_review(year, cleanup=True)

    def advanced_manage(self, year):
        print('1) Take checkpoint  2) List checkpoints  3) Rescan  4) Sync favorites  5) Logs  0) Back')
        choice = input('Action: ').strip()
        command = {'1': 'snapshot', '2': 'snapshots', '3': 'rescan', '4': 'sync-favorites', '5': 'logs'}.get(choice)
        if command:
            self.worker_command(year, command, ['immich-server'] if command == 'logs' else [])


@contextlib.contextmanager
def application_lock(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / '.lock').open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SyncError('Another Photo Triage operation is running') from None
        yield


def main(argv=None, *, tool_dir=None):
    parser = argparse.ArgumentParser(description='Review, publish, and recover photos')
    parser.add_argument('command', nargs='?', default='guide', choices=('guide', 'start', 'stop', 'finish', 'status', 'albums'))
    parser.add_argument('year', nargs='?')
    parser.add_argument('--root')
    parser.add_argument('--location', choices=('local', 'remote'))
    parser.add_argument('--open', action='store_true')
    parser.add_argument('--yes', action='store_true')
    parser.add_argument('--cleanup', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'guide' and not args.year and not sys.stdin.isatty():
        parser.print_help()
        return 0
    settings = load_settings(Path(tool_dir or Path(__file__).resolve().parent.parent))
    os.environ['PHOTO_TRIAGE_EXIFTOOL'] = settings.exiftool
    if settings.sync_config:
        profile = load_config(settings.sync_config, settings.tool_dir)
        if args.root and str(Path(args.root).resolve()) != profile['archive_root']:
            raise SyncError('--root differs from the configured archive root')
    else:
        saved = read_json(settings.tool_dir / '.photo-triage.json', {})
        root = args.root or settings.archive_root or saved.get('archiveRoot')
        if not root:
            if not sys.stdin.isatty():
                raise SyncError('Choose an archive root with --root')
            root = input('Archive root: ').strip()
        archive = Path(root).resolve(strict=True)
        if archive == Path('/') or not archive.is_dir():
            raise SyncError('Choose an existing archive directory')
        atomic_json(settings.tool_dir / '.photo-triage.json', {'archiveRoot': str(archive)})
        profile = {'archive_root': str(archive), 'state_root': str(settings.tool_dir / 'sync-state'), 'sources': []}
    if args.command != 'guide' and (not args.year or len(args.year) != 4 or not args.year.isascii() or not args.year.isdigit()):
        raise SyncError('A four-digit year is required')
    if args.command != 'start' and (args.location or args.open):
        raise SyncError('--location and --open are only valid with start')
    if args.root and args.command not in ('guide', 'start'):
        raise SyncError('--root is only valid with guide or start')
    if args.command != 'finish' and (args.yes or args.cleanup):
        raise SyncError('--yes and --cleanup are only valid with finish')
    with application_lock(Path(profile['state_root'])):
        coordinator = DualCoordinator(profile, settings.tool_dir)
        app = App(coordinator)
        if args.command == 'guide':
            if args.year: raise SyncError('Guide does not accept a year')
            if not sys.stdin.isatty():
                parser.print_help()
                return 0
            app.guide()
        elif args.command == 'start':
            if not args.location:
                with coordinator.location_store.locked() as locations:
                    current = locations.status(args.year)
                if current:
                    args.location = current['location']
                elif sys.stdin.isatty():
                    args.location = app.choose_location()
                else:
                    raise SyncError('Choose --location local or --location remote')
            if args.location:
                coordinator.start_review(args.year, args.location, browser=args.open)
        elif args.command == 'stop':
            print(coordinator.pause_review(args.year))
        elif args.command == 'finish':
            if not args.yes and (not sys.stdin.isatty() or not _yes(f'Finish and publish {args.year}?')):
                raise SyncError('Finishing requires confirmation')
            coordinator.finish_review(args.year, cleanup=args.cleanup)
        elif args.command == 'status':
            app.worker_command(args.year, 'status')
        elif args.command == 'albums':
            coordinator.sync_albums(args.year)
    return 0
