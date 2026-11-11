#!/usr/bin/env python3
"""Opt-in real Immich test with synthetic media and isolated storage.

Run locally, or with --proxmox user@server --container 102. No real source/archive
paths are used. Requires Python 3.11+, ExifTool, Docker/Compose and normal SSH auth.
"""
import argparse
import binascii
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import uuid
import zlib

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'lib'))
from source_sync import inventory


def png(color):
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', binascii.crc32(kind + data) & 0xffffffff)
    rows = b''.join(b'\0' + bytes(color) * 64 for _ in range(64))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 64, 64, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def xmp(tags, rating):
    return ('<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
            f'<rdf:RDF><rdf:Description xmp:Rating="{rating}"><dc:subject><rdf:Bag>' +
            ''.join(f'<rdf:li>{tag}</rdf:li>' for tag in tags) +
            '</rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--proxmox')
    parser.add_argument('--container', type=int, default=102)
    args = parser.parse_args()
    year = '9877'
    name = 'photo-triage-sync-smoke-' + uuid.uuid4().hex[:12]
    def remote(command, **kwargs):
        if args.proxmox:
            command = ['ssh', '-o', 'BatchMode=yes', args.proxmox,
                       shlex.join(['pct', 'exec', str(args.container), '--', *command])]
        return subprocess.run(command, check=True, **kwargs)
    if remote(['docker', 'ps', '-a', '--filter', f'label=com.docker.compose.project=immich-{year}', '-q'],
              capture_output=True, text=True).stdout.strip():
        raise RuntimeError(f'Test year {year} is already in use; refusing to reuse it')
    root = Path(tempfile.mkdtemp(prefix=name + '-', dir='/tmp'))
    remote_root = '/tmp/' + name if args.proxmox else str(root)
    tool = root / 'tool'
    tool.mkdir()
    remote_tool = remote_root + '/tool'
    cache = name + '-models'
    compose = ['docker', 'compose', '-p', 'immich-' + year, '-f', remote_tool + '/docker-compose.yml',
               '--env-file', remote_tool + '/stacks/' + year + '/.env']
    try:
        for filename in ('photo-triage.sh', 'docker-compose.yml'):
            shutil.copy2(PROJECT / filename, tool)
        shutil.copytree(PROJECT / 'lib', tool / 'lib', ignore=shutil.ignore_patterns('__pycache__'))
        for filename in ('photo-triage.sh', 'docker-compose.yml'):
            path = tool / filename
            text = path.read_text().replace('immich-ml-model-cache', cache)
            text = '\n'.join(line for line in text.splitlines() if 'container_name:' not in line) + '\n'
            path.write_text(text)
        api_path = tool / 'lib/api.sh'
        api_path.write_text(api_path.read_text().replace(
            '  owner_id=$(get_admin_user_id "$base_url" "$token") || return',
            '''  local smoke_config
  smoke_config=$(favorites_api GET admin/config) || return
  smoke_config=$(jq -c '.machineLearning.enabled=false | .reverseGeocoding.enabled=false' <<< "$smoke_config") || return
  favorites_api PUT admin/config "$smoke_config" >/dev/null || return
  owner_id=$(get_admin_user_id "$base_url" "$token") || return'''))
        (tool / 'smoke_api.py').write_text('''import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'lib'))
from sync_metadata import Immich
os.environ['PHOTO_SYNC_API_EMAIL']='admin@local'
os.environ['PHOTO_SYNC_API_PASSWORD']='admin'
api=Immich('9877')
api.wait()
assets=api.assets('9877')
if sys.argv[1]=='trash':
    asset=assets['/import/9877/'+sys.argv[2]]
    api.call('DELETE','assets',{'ids':[asset['id']],'force':False})
    assert api.call('GET','assets/'+asset['id'])['isTrashed']
else:
    result={path:api.call('GET','assets/'+asset['id']) for path,asset in assets.items()}
    print(json.dumps(result))
''')
        if args.proxmox:
            archive = root / 'worker.tar'
            with tarfile.open(archive, 'w') as tar:
                tar.add(tool, arcname='tool')
            remote(['mkdir', '-p', remote_root])
            # pct exec forwards stdin; SSH carries the tar stream unchanged.
            command = ['ssh', '-o', 'BatchMode=yes', args.proxmox, shlex.join([
                'pct', 'exec', str(args.container), '--', 'tar', '-xf', '-', '-C', remote_root])]
            with archive.open('rb') as stream:
                subprocess.run(command, stdin=stream, check=True)
            remote(['chown', '-R', 'photo-tirage:photo-tirage', remote_root])
        phones = [root / 'user1', root / 'user2']
        for phone in phones:
            (phone / 'Camera').mkdir(parents=True)
        keep = '20260101_100000.png'
        reject = '20260101_100001.png'
        (phones[0] / 'Camera' / keep).write_bytes(png((0, 128, 0)))
        (phones[0] / 'Camera' / (keep + '.xmp')).write_text(xmp(['Favorite', 'Initial'], 4))
        (phones[0] / 'Camera' / reject).write_bytes(png((128, 0, 0)))
        (phones[1] / 'Camera' / 'IMG-20260101-WA0001.png').write_bytes(png((0, 128, 0)))
        published = root / 'archive'
        published.mkdir()
        config = dict(version=1, sources=[dict(id=p.name, path=str(p)) for p in phones],
                      archive_root=str(published), state_root=str(root / 'state'))
        if args.proxmox:
            config['remote'] = dict(host=args.proxmox, container=args.container, user='photo-tirage',
                                    tool_root=remote_tool, working_root=remote_root + '/working')
        else:
            config['working_root'] = remote_root + '/working'
        profile = root / 'profile.json'
        profile.write_text(json.dumps(config))
        env = dict(os.environ, PHOTO_TRIAGE_SYNC_CONFIG=str(profile), FAVORITE_SYNC_TIMEOUT='300')
        def run(*arguments):
            subprocess.run(['bash', str(tool / 'photo-triage.sh'), *arguments], env=env, check=True)
        def api(*arguments):
            command = ['python3', remote_tool + '/smoke_api.py', *arguments]
            if args.proxmox:
                command = ['runuser', '-u', 'photo-tirage', '--', *command]
            result = remote(command, capture_output=True, text=True)
            return json.loads(result.stdout) if result.stdout else None
        for phone in phones:
            for path in phone.rglob('*.png'):
                run('assign-year', year, '--source', phone.name, '--path', path.relative_to(phone).as_posix())
        original_sources = [inventory(p) for p in phones]
        run('start', year)
        assets = api('inspect')
        active = {p:a for p,a in assets.items() if not a['isTrashed'] and not a['isOffline']}
        assert len(active) == 2, active
        kept = active['/import/' + year + '/' + keep]
        assert kept['isFavorite'] and kept['exifInfo']['rating'] == 4, kept
        api('trash', reject)
        # Add new media while a real Immich Trash entry is pending.
        fast = '20260102_100000.png'
        duplicate_trash = '20260102_100001.png'
        (phones[1] / 'Camera' / fast).write_bytes(png((0, 128, 128)))
        (phones[1] / 'Camera' / duplicate_trash).write_bytes(png((128, 0, 0)))
        for name in (fast, duplicate_trash):
            run('assign-year', year, '--source', 'user2', '--path', 'Camera/' + name)
        run('add', year)
        assets = api('inspect')
        assert assets['/import/' + year + '/' + reject]['isTrashed'], assets
        assert '/import/' + year + '/' + fast in assets, assets
        assert '/import/' + year + '/' + duplicate_trash not in assets, assets
        run('finish', year, '--yes')
        year_dir = published / year
        assert (year_dir / '.deleted' / reject).exists()
        assert not (year_dir / reject).exists()
        # Reconcile external metadata edits into an already initialized database.
        (year_dir / (keep + '.xmp')).write_text(xmp(['External'], 2))
        run('start', year)
        kept = api('inspect')['/import/' + year + '/' + keep]
        assert not kept['isFavorite'] and kept['exifInfo']['rating'] == 2, kept
        assert {t['value'] for t in kept['tags']} == {'External'}, kept
        run('finish', year, '--yes')
        # A later phone sync adds one new photo and another copy of a reject.
        new = '20260201_100000.png'
        (phones[1] / 'Camera' / new).write_bytes(png((0, 0, 128)))
        duplicate = '20260201_100001.png'
        (phones[1] / 'Camera' / duplicate).write_bytes(png((128, 0, 0)))
        for name in (new, duplicate):
            run('assign-year', year, '--source', 'user2', '--path', 'Camera/' + name)
        # Removing a published original is a rejection, including its sidecar.
        (year_dir / keep).unlink()
        run('start', year)
        assets = api('inspect')
        active = {p:a for p,a in assets.items() if not a['isTrashed'] and not a['isOffline']}
        assert set(active) == {'/import/' + year + '/' + new, '/import/' + year + '/' + fast}, active
        run('finish', year, '--yes', '--cleanup')
        assert (year_dir / '.deleted' / keep).exists()
        assert (year_dir / '.deleted' / (keep + '.xmp')).exists()
        assert (year_dir / new).exists()
        assert not (year_dir / duplicate).exists()
        for index, before in enumerate(original_sources):
            after = inventory(phones[index])
            assert all(after[path] == entry for path, entry in before.items()), 'Source changed'
        print('PASS: add with pending Immich Trash, duplicate rejection, metadata refresh, publication and cleanup.')
    finally:
        # This directory and Compose project are created solely by this test.
        with contextlib.suppress(subprocess.CalledProcessError):
            remote([*compose, 'logs', '--no-color', '--tail', '15', 'immich-server'])
        with contextlib.suppress(subprocess.CalledProcessError):
            remote([*compose, 'down', '-v'])
        with contextlib.suppress(subprocess.CalledProcessError):
            remote(['docker', 'volume', 'rm', cache])
        if args.proxmox:
            remote(['rm', '-rf', '--', remote_root])
        # PostgreSQL may own files; use a bounded container cleanup locally only.
        if not args.proxmox and (root / 'tool/stacks').exists():
            remote(['docker', 'run', '--rm', '-v', str(root) + ':/cleanup', '--entrypoint', '/bin/sh',
                    'ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0', '-c',
                    'chown -R "$1:$2" /cleanup', 'sh', str(os.getuid()), str(os.getgid())])
        shutil.rmtree(root)


if __name__ == '__main__':
    import contextlib
    main()
