"""Service-manager entry point for a detached remote synchronization guard."""
from __future__ import annotations

import argparse
from dataclasses import replace
import fcntl
from pathlib import Path
import re
import shlex
import signal
import sys

from docker_stack import require_year
from runtime import YearRuntime
from settings import load_settings
from source_sync import SyncError, atomic_json, read_json
from sync_guard import SyncGuard


def control_directory(tool: Path, year: str, transaction: str) -> Path:
    require_year(year)
    if not re.fullmatch(r'[0-9a-f]{32}', transaction):
        raise SyncError('Invalid remote sync transaction')
    return Path(tool).resolve() / 'snapshots' / year / '.active-sync' / transaction


def launch(proxmox, tool: Path, user: str, year: str, transaction: str):
    """Start an independently supervised service with abnormal-exit recovery."""
    control_directory(tool, year, transaction)
    if not re.fullmatch(r'[a-z_][a-z0-9_-]*', user):
        raise SyncError('Invalid remote service user')
    program = str(Path(tool) / 'lib' / 'sync_guard_service.py')
    common = ['/usr/bin/python3', '-B', program, '--tool', str(tool), '--year', year,
              '--transaction', transaction, '--location', 'remote']
    recover = shlex.join(common + ['recover'])
    return proxmox.container('systemd-run', '--quiet', '--collect', '--service-type=exec',
                             '--unit', f'photo-triage-sync-{year}-{transaction}',
                             '--property', f'User={user}', '--property', f'WorkingDirectory={tool}',
                             '--property', 'TimeoutStopSec=infinity',
                             '--property', f'ExecStopPost={recover}', *common, 'run')


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--tool', type=Path, required=True)
    parser.add_argument('--year', required=True)
    parser.add_argument('--transaction', required=True)
    parser.add_argument('--location', choices=('local', 'remote'), required=True)
    parser.add_argument('action', choices=('run', 'recover', 'heartbeat', 'commit', 'cancel', 'status', 'trash', 'versions'))
    parser.add_argument('--sequence', type=int)
    args = parser.parse_args(argv)
    directory = control_directory(args.tool, args.year, args.transaction)
    if args.action in ('status', 'trash', 'versions'):
        import json
        fallback = {'phase': 'starting'} if args.action == 'status' else None
        result = read_json(directory / (args.action + '.json'), fallback)
        if result is None:
            raise SyncError(f'Remote sync {args.action} is not available yet')
        print(json.dumps(result, ensure_ascii=True))
        return
    if args.action == 'heartbeat':
        if args.sequence is None or args.sequence < 0:
            raise SyncError('A non-negative heartbeat sequence is required')
        atomic_json(directory / 'heartbeat.json', {'transaction': args.transaction, 'sequence': args.sequence})
        return
    if args.action in ('commit', 'cancel'):
        atomic_json(directory / 'release.json', {'transaction': args.transaction,
                                                  'result': 'committed' if args.action == 'commit' else 'cancelled'})
        return
    settings = load_settings(args.tool)
    settings = replace(settings, bind_address='127.0.0.1' if args.location == 'local' else '0.0.0.0',
                       web_host='localhost' if args.location == 'local' else settings.web_host)
    runtime = YearRuntime(settings, args.year)
    guard = SyncGuard(runtime, directory, args.transaction)
    if args.action == 'recover':
        guard.recover()
        return

    def interrupt(signum, frame):
        raise InterruptedError('Remote sync guard was interrupted')

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    lock = directory.parent / '.guard.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SyncError('Another active sync guard is running for this year') from None
        try:
            guard.run()
        except BaseException as exc:
            state = read_json(guard.state_file, {})
            if state.get('phase') == 'preparing':
                guard._status('failed', error=exc)
            raise


if __name__ == '__main__':
    try:
        main()
    except (SyncError, OSError, ValueError, InterruptedError) as exc:
        print(f'Remote sync guard failed: {exc}', file=sys.stderr)
        sys.exit(1)
