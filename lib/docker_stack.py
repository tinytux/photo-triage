"""Docker Compose integration for one isolated review year."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from source_sync import SyncError


_YEAR = re.compile(r'[0-9]{4}\Z')
_STATES = {'running', 'restarting', 'paused', 'removing', 'created', 'exited', 'dead'}
_SERVICES = {'immich-server', 'immich-machine-learning', 'redis', 'database'}


def require_year(year: str) -> str:
    if not isinstance(year, str) or not _YEAR.fullmatch(year) or int(year) == 0:
        raise SyncError(f'Expected a four-digit year: {year!r}')
    return year


def dotenv_path(path: Path) -> str:
    value = str(path)
    if any(char in value for char in '\n\r\t'):
        raise SyncError('Paths containing newlines, carriage returns, or tabs are unsupported')
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise SyncError('Compose paths must be valid UTF-8') from None
    return json.dumps(value.replace('$', '$$'), ensure_ascii=False)


class DockerStack:
    def __init__(self, tool_dir: Path, year: str, *, bind_address='127.0.0.1', version='v3.3.5'):
        self.tool_dir = Path(tool_dir).resolve()
        self.year = require_year(year)
        self.directory = self.tool_dir / 'stacks' / year
        self.env_file = self.directory / '.env'
        self.compose_file = self.tool_dir / 'docker-compose.yml'
        self.bind_address, self.version = bind_address, version

    def compose(self, *args, capture=False):
        env = dict(os.environ, PHOTO_TRIAGE_BIND_ADDRESS=self.bind_address)
        command = ['docker', 'compose', '-p', 'immich-' + self.year, '-f', str(self.compose_file),
                   '--env-file', str(self.env_file), *args]
        try:
            if capture:
                result = subprocess.run(command, env=env, cwd=self.tool_dir,
                                        check=True, capture_output=True, text=True)
            else:
                # Worker stdout is reserved for framed protocol responses.
                result = subprocess.run(command, env=env, cwd=self.tool_dir,
                                        check=True, stdout=subprocess.DEVNULL, text=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise SyncError(f'Docker Compose failed for {self.year}: {exc}') from exc
        return result.stdout if capture else ''

    def create_environment(self, photo_path: Path):
        if self.env_file.exists():
            return
        if not isinstance(self.version, str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}', self.version):
            raise SyncError('Invalid Immich image version')
        photo_path = Path(photo_path).resolve(strict=True)
        if not photo_path.is_dir():
            raise SyncError(f'Archive folder is unavailable: {photo_path}')
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / 'upload').mkdir(exist_ok=True)
        (self.directory / 'pgdata').mkdir(exist_ok=True)
        values = {
            'COMPOSE_PROJECT_NAME': 'immich-' + self.year, 'YEAR': self.year, 'WEB_PORT': self.year,
            'IMMICH_VERSION': self.version, 'DB_USERNAME': 'postgres', 'DB_PASSWORD': 'postgres',
            'DB_DATABASE_NAME': 'immich', 'PHOTO_PATH': dotenv_path(photo_path),
            'UPLOAD_LOCATION': dotenv_path(self.directory / 'upload'),
            'DB_DATA_LOCATION': dotenv_path(self.directory / 'pgdata'),
            'PUID': str(os.getuid()), 'PGID': str(os.getgid()),
        }
        fd, pending = tempfile.mkstemp(prefix='.env.', dir=self.directory)
        try:
            with os.fdopen(fd, 'w') as output:
                for key, value in values.items():
                    output.write(f'{key}={value}\n')
                output.flush()
                os.fsync(output.fileno())
            os.replace(pending, self.env_file)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(pending)

    def containers(self):
        if not self.env_file.is_file():
            return []
        output = self.compose('ps', '--all', '--format', 'json', capture=True)
        try:
            decoder = json.JSONDecoder()
            entries = []
            while output.strip():
                item, used = decoder.raw_decode(output.lstrip())
                stripped = output.lstrip()
                output = stripped[used:]
                entries.extend(item if isinstance(item, list) else [item])
        except (ValueError, TypeError) as exc:
            raise SyncError('Cannot inspect Docker Compose state') from exc
        if any(not isinstance(item, dict) or not isinstance(item.get('Service'), str) or
               item.get('State') not in _STATES for item in entries):
            raise SyncError('Unexpected Docker Compose state')
        return entries

    def activity(self):
        try:
            containers = self.containers()
        except SyncError:
            return 'unavailable'
        return 'active' if any(c['State'] in {'running', 'restarting', 'paused', 'removing'} for c in containers) else 'inactive'

    def healthy(self):
        containers = self.containers()
        return all(any(c['Service'] == service and c['State'] == 'running' and
                       c.get('Health', '') in ('', 'healthy') for c in containers) for service in _SERVICES)

    def photo_path(self):
        try:
            config = json.loads(self.compose('config', '--format', 'json', capture=True))
            volumes = config['services']['immich-server']['volumes']
            matches = [v['source'].replace('$$', '$') for v in volumes
                       if v.get('type') == 'bind' and v.get('target') == '/import/' + self.year]
            if len(matches) != 1 or not matches[0]:
                raise ValueError
            return Path(matches[0])
        except (ValueError, TypeError, KeyError) as exc:
            raise SyncError('Cannot verify the Compose photo mount') from exc

    def database_path(self):
        try:
            config = json.loads(self.compose('config', '--format', 'json', capture=True))
            volumes = config['services']['database']['volumes']
            matches = [v['source'].replace('$$', '$') for v in volumes
                       if v.get('type') == 'bind' and v.get('target') == '/var/lib/postgresql/data']
            if len(matches) != 1 or not matches[0]:
                raise ValueError
            return Path(matches[0])
        except (ValueError, TypeError, KeyError) as exc:
            raise SyncError('Cannot verify the Compose database mount') from exc

    def start(self):
        self.compose('up', '-d')

    def stop(self):
        if self.env_file.is_file():
            self.compose('stop')

    def scan(self, api):
        if self.activity() != 'active':
            raise SyncError(f'Start {self.year} before requesting a scan')
        library = api.ensure_safety(self.year)
        api.call('POST', f'libraries/{library}/scan', {})
