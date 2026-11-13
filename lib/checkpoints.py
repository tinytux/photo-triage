"""Independent, checksum-aware checkpoints and safe file recovery."""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from source_sync import SyncError


NAME = re.compile(r"\d{8}-\d{6}(?:-\d{6})?\Z")


def _outside_storage(path: Path, *roots: Path) -> None:
    path = path.resolve(strict=True)
    if path == Path('/'):
        raise SyncError('Filesystem root cannot be an archive')
    for root in roots:
        root = root.resolve()
        if root == Path('/') or path == root or path in root.parents or root in path.parents:
            raise SyncError(f'Archive {path} overlaps storage {root}')


class Checkpoints:
    def __init__(self, snapshots: Path, stacks: Path):
        self.snapshots = Path(snapshots)
        self.stacks = Path(stacks)

    def list(self, year: str) -> list[Path]:
        directory = self.snapshots / year
        if not directory.is_dir():
            return []
        return sorted(p for p in directory.iterdir() if NAME.fullmatch(p.name) and p.is_dir() and not p.is_symlink())

    def select(self, year: str, selection: str = '--baseline') -> Path:
        items = self.list(year)
        if selection == '--baseline':
            chosen = items[0] if items else None
        elif selection == '--session':
            chosen = items[-1] if items else None
        elif NAME.fullmatch(selection):
            chosen = next((p for p in items if p.name == selection), None)
        else:
            raise SyncError(f'Invalid checkpoint name: {selection}')
        if chosen is None:
            raise SyncError(f'No matching checkpoint for {year}')
        return chosen.resolve(strict=True)

    def take(self, year: str, path: Path) -> Path:
        path = Path(path).resolve(strict=True)
        _outside_storage(path, self.snapshots, self.stacks)
        directory = self.snapshots / year
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            name = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
            target = directory / name
            sequence = 0
            while target.exists() or target.is_symlink():
                sequence += 1
                target = directory / f'{name}-{sequence:06d}'
            previous = self.list(year)
            pending = Path(tempfile.mkdtemp(prefix=f'.pending-{name}.', dir=directory))
            try:
                command = ['rsync', '-aH']
                if previous:
                    command += ['-c', f'--link-dest={previous[-1].resolve()}']
                command += ['--', str(path) + '/', str(pending) + '/']
                subprocess.run(command, check=True)
                os.rename(pending, target)
                return target
            finally:
                if pending.exists():
                    shutil.rmtree(pending)

    @staticmethod
    def _files(root: Path) -> dict[str, tuple]:
        root = Path(root)
        if not root.is_dir():
            raise SyncError(f'Archive folder is unavailable: {root}')
        result = {}
        def error(exc):
            raise exc
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=error):
            for name in list(dirs):
                candidate = Path(directory) / name
                if candidate.is_symlink():
                    dirs.remove(name)
                    files.append(name)
            for name in files:
                candidate = Path(directory) / name
                relative = candidate.relative_to(root).as_posix()
                info = candidate.lstat()
                if stat.S_ISLNK(info.st_mode):
                    result[relative] = ('link', os.readlink(candidate))
                elif stat.S_ISREG(info.st_mode):
                    with candidate.open('rb') as stream:
                        result[relative] = ('file', hashlib.file_digest(stream, 'sha256').hexdigest())
                else:
                    raise SyncError(f'Unsupported file type: {candidate}')
        return result

    def changes(self, live: Path, checkpoint: Path) -> dict[str, list[str]]:
        current, old = self._files(live), self._files(checkpoint)
        return {'deleted': sorted(old.keys() - current.keys()),
                'added': sorted(current.keys() - old.keys()),
                'modified': sorted(p for p in current.keys() & old.keys() if current[p] != old[p])}

    def restore(self, year: str, live: Path, checkpoint: Path, paths: list[str], *, overwrite: bool = False,
                on_checkpoint=None) -> Path:
        live = Path(live).resolve(strict=True)
        checkpoint = Path(checkpoint).resolve(strict=True)
        unique = list(dict.fromkeys(paths))
        if not unique:
            raise SyncError('Select at least one file to restore')
        for relative in unique:
            source = safe_recovery_path(checkpoint, relative)
            destination = safe_recovery_path(live, relative)
            if not source.is_file() or source.is_symlink():
                raise SyncError(f'Not a regular checkpoint file: {relative!r}')
            if destination.exists() and (not destination.is_file() or not overwrite):
                raise SyncError(f'Existing destination is protected: {relative!r}')
        recovery = self.take(year, live)
        if on_checkpoint:
            on_checkpoint()
        for relative in unique:
            source = safe_recovery_path(checkpoint, relative)
            destination = safe_recovery_path(live, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            safe_recovery_path(live, relative)
            fd, temporary = tempfile.mkstemp(prefix='.photo-triage-restore.', dir=destination.parent)
            os.close(fd)
            try:
                shutil.copy2(source, temporary, follow_symlinks=False)
                if overwrite:
                    os.replace(temporary, destination)
                else:
                    os.link(temporary, destination, follow_symlinks=False)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary)
        return recovery


def safe_recovery_path(root: Path, relative: str) -> Path:
    root = Path(root)
    if (not relative or relative.startswith('/') or relative.endswith('/') or '//' in relative or
            any(part in ('.', '..') for part in relative.split('/'))):
        raise SyncError(f'Expected a safe relative file path: {relative!r}')
    if not root.is_dir() or root.is_symlink() or root.resolve() != root:
        raise SyncError(f'Recovery base is unavailable or a symlink: {root}')
    target = root
    for part in relative.split('/'):
        target = target / part
        if target.is_symlink():
            raise SyncError(f'Recovery refuses symlinks: {target}')
    return target
