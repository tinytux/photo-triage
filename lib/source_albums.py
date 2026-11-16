"""Maintain Immich phone albums without changing assets or their Trash state."""
from __future__ import annotations

from source_sync import SyncError, atomic_json, read_json

NAMES = {'user1': 'User1', 'user2': 'User2'}


def source_paths(state, year):
    """Return current working paths and their first recorded phone source."""
    data = state.get('years', {}).get(year)
    if not isinstance(data, dict):
        raise SyncError(f'No source inventory for {year}')
    known = state.get('known', {})
    paths, unresolved = {}, 0
    for entity in data.get('entities', {}).values():
        bundle = entity.get('w') or entity.get('last')
        if not bundle or not bundle.get('media') or bundle['path'].startswith('.deleted/'):
            continue
        digest = bundle.get('files', {}).get('original', {}).get('sha256')
        record = known.get(digest, {})
        origins = record.get('origins', [])
        source = origins[0].get('source') if origins and isinstance(origins[0], dict) else None
        if source not in NAMES:
            unresolved += 1
            continue
        path = bundle['path']
        if path in paths and paths[path] != source:
            raise SyncError(f'Conflicting source assignments for {path!r}')
        paths[path] = source
    return paths, not data.get('last_scan_incomplete', False) and unresolved == 0, unresolved


def _bulk(api, method, album_id, identities):
    for offset in range(0, len(identities), 500):
        ids = identities[offset:offset + 500]
        response = api.call(method, f'albums/{album_id}/assets', {'ids': ids})
        if (not isinstance(response, list) or len(response) != len(ids) or
                any(not isinstance(item, dict) or item.get('success') is not True for item in response) or
                sorted(item.get('id') for item in response) != sorted(ids)):
            raise SyncError('Immich did not update every album membership; retry synchronization')


def _members(api, album_id):
    page, result = 1, set()
    while True:
        response = api.call('POST', 'search/metadata', {'albumIds': [album_id], 'page': page,
                            'size': 500, 'withDeleted': True, 'withStacked': True})
        data = response.get('assets') if isinstance(response, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            raise SyncError('Cannot inspect album membership')
        for asset in data['items']:
            identity = asset.get('id') if isinstance(asset, dict) else None
            if not isinstance(identity, str) or not identity or identity in result:
                raise SyncError('Invalid or duplicate album asset')
            result.add(identity)
        next_page = data.get('nextPage')
        if next_page is None:
            return result
        if not isinstance(next_page, str) or not next_page.isdigit() or int(next_page) <= page:
            raise SyncError('Invalid album search pagination')
        page = int(next_page)


def synchronize(api, year, paths, complete, registry_file):
    if not isinstance(paths, dict) or any(not isinstance(path, str) or source not in NAMES
                                          for path, source in paths.items()):
        raise SyncError('Invalid album source mapping')
    api.login()
    library = api.library(year)['id']
    api.wait_for_jobs()
    assets = api.assets(library)
    by_path, by_id = {}, {}
    for asset in assets:
        path, identity = asset.get('originalPath'), asset.get('id')
        if not isinstance(path, str) or not isinstance(identity, str) or not isinstance(asset.get('isTrashed'), bool):
            raise SyncError('Incomplete Immich asset data; album synchronization stopped')
        if path in by_path:
            raise SyncError(f'Ambiguous Immich asset path: {path!r}')
        by_path[path], by_id[identity] = asset, asset
    wanted = {source: set() for source in NAMES}
    missing = 0
    for path, source in paths.items():
        asset = by_path.get(f'/import/{year}/{path}')
        if asset is None:
            missing += 1
        elif not asset['isTrashed']:
            wanted[source].add(asset['id'])
    mapped_paths = {f'/import/{year}/{path}' for path in paths}
    unaccounted = sum(not asset['isTrashed'] and path not in mapped_paths
                      for path, asset in by_path.items())
    allow_removals = complete and missing == 0 and unaccounted == 0
    registry = read_json(registry_file, {'version': 1, 'libraries': {}})
    if (not isinstance(registry, dict) or registry.get('version') != 1 or
            not isinstance(registry.get('libraries'), dict)):
        raise SyncError('Invalid source album registry')
    current = registry['libraries'].setdefault(library, {'albums': {}})
    if not isinstance(current, dict) or not isinstance(current.get('albums'), dict):
        raise SyncError('Invalid source album registry for this library')
    albums = api.call('GET', 'albums')
    if not isinstance(albums, list):
        raise SyncError('Invalid Immich album list')
    # Check every name before creating or changing any album.
    for source, name in NAMES.items():
        matching = [album for album in albums if album.get('albumName') == name]
        saved = current['albums'].get(source)
        if saved:
            if len(matching) != 1 or matching[0].get('id') != saved:
                raise SyncError(f'Managed album {name!r} is missing, renamed or ambiguous')
        elif matching:
            raise SyncError(f'Album {name!r} already exists and is not registered; inspect before continuing')
    for source, name in NAMES.items():
        if source not in current['albums']:
            created = api.call('POST', 'albums', {'albumName': name})
            if not isinstance(created, dict) or not isinstance(created.get('id'), str):
                raise SyncError(f'Cannot create album {name!r}')
            current['albums'][source] = created['id']
            atomic_json(registry_file, registry)
    summary = []
    for source, name in NAMES.items():
        album_id = current['albums'][source]
        present = _members(api, album_id)
        additions = sorted(wanted[source] - present)
        removals = []
        if allow_removals:
            for identity in sorted(present - wanted[source]):
                # Never alter membership of trashed/offline or unknown assets.
                asset = by_id.get(identity)
                if asset is None:
                    asset = api.call('GET', 'assets/' + identity)
                if (isinstance(asset, dict) and asset.get('isTrashed') is False and
                        asset.get('isOffline') is False):
                    removals.append(identity)
        _bulk(api, 'PUT', album_id, additions)
        _bulk(api, 'DELETE', album_id, removals)
        summary.append(f'{name}: {len(additions)} added, {len(removals)} removed')
    if not allow_removals:
        summary.append(f'Album removals deferred: incomplete source or asset inventory '
                       f'({missing} missing, {unaccounted} unaccounted)')
    return '; '.join(summary)
