"""Read an Immich Trash snapshot without modifying the library or files."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import re

from checkpoints import safe_recovery_path
from source_sync import SyncError


def _validate_asset(asset, library, *, identity=None, require_link=True):
    if (not isinstance(asset, dict) or asset.get('libraryId') != library or
            not isinstance(asset.get('id'), str) or not asset['id'] or
            (identity is not None and asset['id'] != identity) or
            not isinstance(asset.get('originalPath'), str) or '\x00' in asset['originalPath'] or
            not isinstance(asset.get('isTrashed'), bool)):
        raise SyncError('Invalid or cross-library Immich Trash response')
    linked = asset.get('livePhotoVideoId')
    if require_link and linked is not None and (not isinstance(linked, str) or not linked):
        raise SyncError('Invalid Live Photo companion ID')


def _relative(year, root, path):
    prefix = f'/import/{year}/'
    if not path.startswith(prefix):
        raise SyncError(f'Trash asset is outside this year: {path!r}')
    relative = path[len(prefix):]
    if '.deleted' in relative.split('/'):
        raise SyncError('Trash asset is already inside .deleted')
    safe_recovery_path(root, relative)
    return relative


def _companions(relative):
    path = PurePosixPath(relative)
    stem = str(path.with_suffix('')) if path.suffix else relative
    return {relative + '.xmp', stem + '.xmp'}


def collect_trash(api, year: str, root: Path, *, already_preserved=None) -> dict:
    """Collect all Trash originals and XMP companions into a version-one plan."""
    root = Path(root).resolve(strict=True)
    if api.token is None:
        api.login()
    library = api.library(year)['id']
    assets, page = [], 1
    while True:
        response = api.call('POST', 'search/metadata', {'libraryId': library, 'page': page,
                            'size': 500, 'withDeleted': True, 'withStacked': True})
        data = response.get('assets') if isinstance(response, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            raise SyncError('Invalid Immich Trash search response')
        for asset in data['items']:
            _validate_asset(asset, library)
            assets.append(asset)
        next_page = data.get('nextPage')
        if next_page is None:
            break
        if not isinstance(next_page, str) or not next_page.isdigit() or int(next_page) <= page:
            raise SyncError('Invalid Immich Trash search pagination')
        page = int(next_page)

    by_id = {asset['id']: asset for asset in assets}
    linked = {asset['livePhotoVideoId'] for asset in assets
              if asset['isTrashed'] and asset.get('livePhotoVideoId')}
    for identity in sorted(linked - by_id.keys()):
        if not re.fullmatch(r'[a-zA-Z0-9-]+', identity):
            raise SyncError('Invalid Live Photo companion ID')
        asset = api.call('GET', 'assets/' + identity)
        _validate_asset(asset, library, identity=identity, require_link=False)
        by_id[identity] = asset

    selected = {identity for identity, asset in by_id.items() if asset['isTrashed']} | linked
    kept_links = {asset.get('livePhotoVideoId') for asset in by_id.values() if not asset['isTrashed']}
    kept = [asset for identity, asset in by_id.items() if identity not in selected or identity in kept_links]
    kept_companions = set()
    for asset in kept:
        path = asset['originalPath']
        if path.startswith(f'/import/{year}/'):
            kept_companions.update(_companions(_relative(year, root, path)))

    entries = {}
    for identity in sorted(selected):
        asset = by_id[identity]
        path = asset['originalPath']
        if (path.startswith('/data/') and asset.get('type') == 'VIDEO' and
                asset.get('visibility') == 'hidden' and not asset['isTrashed']):
            continue
        relative = _relative(year, root, path)
        source = safe_recovery_path(root, relative)
        if not source.exists():
            if already_preserved and already_preserved(relative):
                continue
            raise SyncError(f'Trash original is missing; recover it before finishing: {relative!r}')
        if not source.is_file():
            raise SyncError(f'Trash original is not a regular file: {relative!r}')
        action = 'copy' if identity in kept_links else 'move'
        previous = entries.get(relative)
        entries[relative] = {'source': relative, 'destination': '.deleted/' + relative,
                             'action': 'copy' if action == 'copy' or previous and previous['action'] == 'copy' else 'move',
                             'done': False}
        for companion in _companions(relative):
            candidate = safe_recovery_path(root, companion)
            if not candidate.exists():
                continue
            if not candidate.is_file():
                raise SyncError(f'Trash sidecar is not a regular file: {companion!r}')
            action = 'copy' if companion in kept_companions else 'move'
            previous = entries.get(companion)
            entries[companion] = {'source': companion, 'destination': '.deleted/' + companion,
                                  'action': 'copy' if action == 'copy' or previous and previous['action'] == 'copy' else 'move',
                                  'done': False}
    return {'version': 1, 'photoPath': str(root), 'libraryId': library,
            'complete': False, 'entries': [entries[key] for key in sorted(entries)]}
