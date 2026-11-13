"""Immich API operations for a single year's external library."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from source_sync import SyncError, atomic_json, read_json


class ImmichClient:
    def __init__(self, base_url: str, email: str, password: str, *, timeout: int = 1800):
        self.base_url = base_url.rstrip('/') + '/api/'
        self.email, self.password = email, password
        self.token = None
        if timeout <= 0:
            raise SyncError('Favorite synchronization timeout must be positive')
        self.timeout = timeout

    def call(self, method: str, endpoint: str, data=None):
        headers = {'Content-Type': 'application/json'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        request = urllib.request.Request(self.base_url + endpoint,
                                         json.dumps(data).encode() if data is not None else None,
                                         headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
                return json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            raise SyncError(f'Immich {method} {endpoint}: HTTP {exc.code}') from None
        except (OSError, ValueError) as exc:
            raise SyncError(f'Immich {method} {endpoint} failed: {type(exc).__name__}') from None

    def login(self, *, create=False, name='Admin'):
        if create:
            try:
                self.call('POST', 'auth/admin-sign-up', {'email': self.email, 'password': self.password, 'name': name})
            except SyncError:
                # Existing installations refuse signup; login remains authoritative.
                pass
        response = self.call('POST', 'auth/login', {'email': self.email, 'password': self.password})
        token = response.get('accessToken') if isinstance(response, dict) else None
        if not isinstance(token, str) or not token:
            raise SyncError('Immich login did not return an access token')
        self.token = token

    def library(self, year: str):
        libraries = self.call('GET', 'libraries')
        if not isinstance(libraries, list):
            raise SyncError('Immich returned an invalid library list')
        matches = [lib for lib in libraries if isinstance(lib, dict) and lib.get('importPaths') == [f'/import/{year}']]
        if len(matches) != 1 or not isinstance(matches[0].get('id'), str) or not matches[0]['id']:
            raise SyncError(f'Cannot identify the Immich library for {year}')
        return matches[0]

    def wait_for_server(self, timeout: int = 180):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self.call('GET', 'server/ping')
                return
            except SyncError:
                time.sleep(2)
        raise SyncError(f'Timed out waiting for Immich at {self.base_url}')

    def configure_library(self, year: str, *, name='Admin'):
        self.login(create=True, name=name)
        owner = self.call('GET', 'users/me')
        if not isinstance(owner, dict) or not isinstance(owner.get('id'), str) or not owner['id']:
            raise SyncError('Immich did not return an admin user ID')
        self.call('PUT', 'users/me/preferences', {'ratings': {'enabled': True},
                                                   'tags': {'enabled': True, 'sidebarWeb': True}})
        libraries = self.call('GET', 'libraries')
        if not isinstance(libraries, list):
            raise SyncError('Invalid Immich library list')
        path = f'/import/{year}'
        matches = [item for item in libraries if isinstance(item, dict) and path in item.get('importPaths', [])]
        if len(matches) > 1:
            raise SyncError(f'Multiple Immich libraries contain {path}')
        if matches:
            library = matches[0]
        else:
            library = self.call('POST', 'libraries', {'ownerId': owner['id'], 'name': f'Year {year}'})
        if not isinstance(library, dict) or not isinstance(library.get('id'), str) or not library['id']:
            raise SyncError('Immich did not return a library ID')
        exclusions = library.get('exclusionPatterns', [])
        if not isinstance(exclusions, list) or not all(isinstance(item, str) for item in exclusions):
            raise SyncError('Invalid Immich library exclusions')
        patterns = sorted(set(exclusions + ['**/.deleted/**', '**/*.xmp_original',
                                             '**/*_original.xmp', '**/*_original']))
        self.call('PUT', f"libraries/{library['id']}", {'importPaths': [path], 'exclusionPatterns': patterns})
        self.ensure_safety(year)
        self.call('POST', f"libraries/{library['id']}/scan", {})
        return library['id']

    def ensure_safety(self, year: str):
        config = self.call('GET', 'admin/config')
        trash = config.get('trash') if isinstance(config, dict) else None
        if (not isinstance(trash, dict) or not isinstance(trash.get('enabled'), bool) or
                not isinstance(trash.get('days'), (int, float)) or isinstance(trash['days'], bool) or trash['days'] < 0):
            raise SyncError('Cannot verify Immich Trash retention')
        if not trash['enabled'] or trash['days'] < 36500:
            trash['enabled'], trash['days'] = True, max(trash['days'], 36500)
            self.call('PUT', 'admin/config', config)
            config = self.call('GET', 'admin/config')
            if not config.get('trash', {}).get('enabled') or config['trash'].get('days', 0) < 36500:
                raise SyncError('Immich did not retain the Trash settings')
        library = self.library(year)
        exclusions = library.get('exclusionPatterns')
        if not isinstance(exclusions, list) or not all(isinstance(item, str) for item in exclusions):
            raise SyncError('Cannot verify library exclusion patterns')
        if '**/.deleted/**' not in exclusions:
            self.call('PUT', f"libraries/{library['id']}", {'exclusionPatterns': sorted(set(exclusions + ['**/.deleted/**']))})
            if '**/.deleted/**' not in self.library(year).get('exclusionPatterns', []):
                raise SyncError('Immich did not retain the Trash exclusion')
            self.call('POST', f"libraries/{library['id']}/scan", {})
        return library['id']

    def wait_for_jobs(self, queues=('library', 'metadataExtraction', 'sidecar')):
        deadline, idle = time.monotonic() + self.timeout, 0
        while time.monotonic() < deadline:
            busy = 0
            for name in queues:
                queue = self.call('GET', 'queues/' + name)
                stats = queue.get('statistics') if isinstance(queue, dict) else None
                if (not isinstance(stats, dict) or queue.get('name') != name or
                        not isinstance(queue.get('isPaused'), bool) or
                        any(not isinstance(stats.get(key), (int, float)) or isinstance(stats[key], bool) or stats[key] < 0
                            for key in ('active', 'waiting', 'delayed', 'paused', 'failed'))):
                    raise SyncError(f'Cannot verify the {name} queue')
                if stats['failed']:
                    raise SyncError(f'Immich {name} has failed jobs; retry them before continuing')
                busy += sum(stats[key] for key in ('active', 'waiting', 'delayed', 'paused'))
            idle = idle + 1 if busy == 0 else 0
            if idle >= 2:
                return
            time.sleep(2)
        raise SyncError('Immich metadata synchronization timed out')

    def assets(self, library: str, *, tag: str | None = None):
        page, assets, seen_pages = 1, [], set()
        while True:
            payload = {'libraryId': library, 'page': page, 'size': 500, 'withDeleted': True, 'withStacked': True}
            if tag:
                payload['tagIds'] = [tag]
            response = self.call('POST', 'search/metadata', payload)
            page_data = response.get('assets') if isinstance(response, dict) else None
            if not isinstance(page_data, dict) or not isinstance(page_data.get('items'), list):
                raise SyncError('Invalid Immich asset search response')
            for asset in page_data['items']:
                if (not isinstance(asset, dict) or not isinstance(asset.get('id'), str) or not asset['id'] or
                        not isinstance(asset.get('isFavorite'), bool) or not isinstance(asset.get('isOffline'), bool)):
                    raise SyncError('Invalid Immich asset in search response')
                if not asset['isOffline']:
                    assets.append(asset)
            next_page = page_data.get('nextPage')
            if next_page is None:
                return assets
            if not isinstance(next_page, str) or not next_page.isdigit() or int(next_page) <= page or next_page in seen_pages:
                raise SyncError('Invalid Immich search pagination')
            seen_pages.add(next_page)
            page = int(next_page)

    def _update(self, method: str, endpoint: str, identities: list[str], *, heart=None):
        for offset in range(0, len(identities), 500):
            ids = identities[offset:offset + 500]
            payload = {'ids': ids}
            if heart is not None:
                payload['isFavorite'] = heart
            response = self.call(method, endpoint, payload)
            if endpoint != 'assets':
                if (not isinstance(response, list) or any(not isinstance(item, dict) or item.get('success') is not True for item in response) or
                        sorted(item.get('id') for item in response) != sorted(ids)):
                    raise SyncError('Immich could not update every Favorite tag')

    def synchronize_favorites(self, year: str, state_file, *, export=True):
        if self.token is None:
            self.login()
        library = self.library(year)['id']
        self.wait_for_jobs()
        tags = self.call('GET', 'tags')
        if not isinstance(tags, list):
            raise SyncError('Invalid Immich tags')
        favorite = [tag for tag in tags if isinstance(tag, dict) and tag.get('value') == 'Favorite']
        if len(favorite) > 1 or (favorite and not isinstance(favorite[0].get('id'), str)):
            raise SyncError('Duplicate or invalid Favorite tag')
        tag_id = favorite[0]['id'] if favorite else None
        assets = self.assets(library)
        tagged = {asset['id'] for asset in self.assets(library, tag=tag_id)} if tag_id else set()
        state = read_json(state_file, {'libraryId': '', 'assets': {}})
        if (not isinstance(state, dict) or not isinstance(state.get('libraryId'), str) or
                not isinstance(state.get('assets'), dict) or any(value is not True for value in state['assets'].values())):
            raise SyncError('Cannot read favorites initialization state')
        known = state['assets'] if state['libraryId'] == library else {}
        restored = {a['id'] for a in assets if not a['isFavorite'] and a['id'] in tagged and a['id'] not in known}
        self._update('PUT', 'assets', sorted(restored), heart=True)
        if export:
            add = sorted(a['id'] for a in assets if (a['isFavorite'] or a['id'] in restored) and a['id'] not in tagged)
            remove = sorted(a['id'] for a in assets if not a['isFavorite'] and a['id'] not in restored and a['id'] in tagged)
            if add and not tag_id:
                created = self.call('PUT', 'tags', {'tags': ['Favorite']})
                favorite = [tag for tag in created if tag.get('value') == 'Favorite'] if isinstance(created, list) else []
                if len(favorite) != 1 or not isinstance(favorite[0].get('id'), str):
                    raise SyncError('Cannot create Favorite tag')
                tag_id = favorite[0]['id']
            if tag_id:
                self._update('PUT', f'tags/{tag_id}/assets', add)
                self._update('DELETE', f'tags/{tag_id}/assets', remove)
            self.wait_for_jobs()
        atomic_json(state_file, {'libraryId': library,
                                 'assets': {**known, **{a['id']: True for a in assets}}})
