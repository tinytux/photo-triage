#!/usr/bin/env python3
"""Opt-in live smoke test using synthetic photos and an isolated Compose project."""
from __future__ import annotations

import binascii
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import uuid
import zlib

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'lib'))
from immich_api import ImmichClient
from active_controller import ActiveController, LocalGuard
from sync_coordinator import Client
from runtime import YearRuntime
from source_sync import bundles, inventory, read_json
from source_albums import synchronize as synchronize_albums

YEAR = '9876'


def chunk(kind, data):
    return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', binascii.crc32(kind + data) & 0xffffffff)


def image(path, color):
    rows = b''.join(b'\0' + bytes(color) * 64 for _ in range(64))
    data = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 64, 64, 8, 2, 0, 0, 0))
    path.write_bytes(data + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


class SmokeAPI(ImmichClient):
    def configure_library(self, year, *, name='Admin'):
        self.login(create=True, name=name)
        config = self.call('GET', 'admin/config')
        config['machineLearning']['enabled'] = False
        config['reverseGeocoding']['enabled'] = False
        self.call('PUT', 'admin/config', config)
        return super().configure_library(year, name=name)


def main():
    project = 'immich-' + YEAR
    existing = subprocess.run(['docker', 'ps', '-aq', '--filter', f'label=com.docker.compose.project={project}'],
                              check=True, capture_output=True, text=True).stdout.strip()
    if existing:
        raise RuntimeError(f'Refusing to reuse existing Docker project {project}')
    for key in ('COMPOSE_PROJECT_NAME', 'YEAR', 'WEB_PORT', 'DB_USERNAME', 'DB_PASSWORD', 'DB_DATABASE_NAME',
                'PHOTO_PATH', 'UPLOAD_LOCATION', 'DB_DATA_LOCATION', 'PUID', 'PGID'):
        os.environ.pop(key, None)
    root = Path(tempfile.mkdtemp(prefix='photo-triage-python-smoke-'))
    tool = root / 'tool'
    archive = root / 'archive' / YEAR
    tool.mkdir(); (archive / '.deleted').mkdir(parents=True)
    volume = 'photo-triage-smoke-' + uuid.uuid4().hex[:12]
    compose = '\n'.join(line for line in (PROJECT / 'docker-compose.yml').read_text().splitlines()
                        if 'container_name:' not in line).replace('immich-ml-model-cache', volume) + '\n'
    (tool / 'docker-compose.yml').write_text(compose)
    shutil.copytree(PROJECT / 'lib', tool / 'lib',
                    ignore=shutil.ignore_patterns('*.sh', '__pycache__', '*.pyc'))
    worker_runtime = tool / 'lib/runtime.py'
    source = worker_runtime.read_text()
    old_volume = "self.model_cache_volume = 'immich-ml-model-cache'"
    if source.count(old_volume) != 1:
        raise RuntimeError('Cannot isolate the worker model volume')
    worker_runtime.write_text(source.replace(old_volume, f'self.model_cache_volume = {volume!r}'))
    (tool / '.photo-triage.toml').write_text('favorite_sync_timeout = 300\n')
    for name, color in [('keep.png', (0, 128, 0)), ('reject.png', (200, 0, 0)),
                        ('.deleted/preexisting.png', (0, 0, 200))]:
        image(archive / name, color)
    (archive / 'reject.png.xmp').write_text('''<?xml version="1.0"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="3"/>
</rdf:RDF></x:xmpmeta>''')
    published = root / 'published' / YEAR
    shutil.copytree(archive, published)
    initial = bundles(inventory(published))
    entities = {str(index): {'a': bundle, 'w': bundle} for index, bundle in enumerate(initial.values())}
    sync_state = {'version': 1, 'years': {YEAR: {'entities': entities}}, 'known': {},
                  'assignments': {}, 'sources': {}}
    settings = SimpleNamespace(tool_dir=tool, bind_address='127.0.0.1', web_host='localhost',
                               admin_email='admin@local', admin_password='admin', admin_name='Admin',
                               immich_version='v3.3.5', favorite_sync_timeout=300)
    runtime = YearRuntime(settings, YEAR, api_factory=SmokeAPI)
    runtime.model_cache_volume = volume
    cleanup_ok = False
    guards = []
    try:
        with runtime.locked():
            runtime.start(archive.parent)
        # Exercise stop and restart through the actual framed Python worker.
        with Client({'working_root': str(archive.parent)}, tool, YEAR) as worker:
            worker.call('command', command='stop')
            worker.call('command', command='start')
        api = runtime.api
        api.login()
        library = api.library(YEAR)['id']
        assets = api.assets(library)
        assert len(assets) == 2 and all('/.deleted/' not in a['originalPath'] for a in assets)
        reject = next(a['id'] for a in assets if a['originalPath'].endswith('/reject.png'))
        api.call('DELETE', 'assets', {'ids': [reject], 'force': False})
        assert api.call('GET', 'assets/' + reject)['isTrashed'] is True
        registry = root / 'album-registry.json'
        album_paths = {'keep.png': 'user1', 'reject.png': 'user2'}
        synchronize_albums(api, YEAR, album_paths, True, registry)
        ids = read_json(registry)['libraries'][library]['albums']
        user1 = api.call('POST', 'search/metadata', {'albumIds': [ids['user1']], 'page': 1, 'size': 500})
        user2 = api.call('POST', 'search/metadata', {'albumIds': [ids['user2']], 'page': 1, 'size': 500})
        assert len(user1['assets']['items']) == 1 and not user2['assets']['items']
        assert api.call('GET', 'assets/' + reject)['isTrashed'] is True
        synchronize_albums(api, YEAR, album_paths, True, registry)
        image(published / 'new.png', (100, 100, 100))

        def sync(state):
            guard = LocalGuard(tool, YEAR, uuid.uuid4().hex)
            guards.append(guard)
            config = {'working_root': str(archive.parent)}
            controller = ActiveController(YEAR, published, root / 'sync-state',
                                          state['years'][YEAR]['entities'],
                                          lambda: Client(config, tool, YEAR), guard, sync_state=state)
            controller.run()
            guard.process.wait(timeout=30)
            return read_json(root / 'sync-state/state.json')

        sync_state = sync(sync_state)
        assert (published / '.deleted/reject.png').is_file()
        assert not (published / 'reject.png').exists()
        assert (archive / 'reject.png').is_file()
        assert (archive / 'new.png').is_file()
        assert runtime.stack.activity() == 'active'
        api.login()
        api.wait_for_jobs()
        assert api.call('GET', 'assets/' + reject)['isTrashed'] is True
        assert any(a['originalPath'].endswith('/new.png') for a in api.assets(library))
        api.call('POST', 'trash/restore/assets', {'ids': [reject]})
        api.wait_for_jobs()
        sync_state = sync(sync_state)
        assert (published / 'reject.png').is_file()
        assert not (published / '.deleted/reject.png').exists()
        api.login()
        api.call('DELETE', 'assets', {'ids': [reject], 'force': False})
        assert api.call('GET', 'assets/' + reject)['isTrashed'] is True
        with runtime.locked():
            runtime.finish(confirmed=True)
        assert not (archive / 'reject.png').exists()
        assert (archive / '.deleted/reject.png').is_file()
        assert (archive / '.deleted/reject.png.xmp').is_file()
        assert (archive / 'keep.png').is_file()
        with runtime.locked():
            runtime.start(archive.parent)
        api.wait_for_jobs()
        assets = api.assets(api.library(YEAR)['id'])
        assert all('/.deleted/' not in a['originalPath'] for a in assets)
        print('PASS: Python active sync, upload, Trash restore, finish, and restart with synthetic photos.')
    finally:
        for guard in guards:
            process = getattr(guard, 'process', None)
            if process and process.poll() is None:
                guard.release(False)
                try:
                    process.wait(timeout=45)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=10)
            if process and process.returncode:
                log = guard.directory / 'guard.log'
                if log.exists(): print(log.read_text(), file=sys.stderr)
        if runtime.stack.env_file.exists():
            try:
                with runtime.locked():
                    runtime.destroy()
                cleanup_ok = True
            except Exception as exc:
                print(f'Smoke cleanup incomplete; disposable data remains in {root}: {exc}', file=sys.stderr)
        else:
            cleanup_ok = True
        subprocess.run(['docker', 'volume', 'rm', volume], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if cleanup_ok:
            shutil.rmtree(root)


if __name__ == '__main__':
    main()
