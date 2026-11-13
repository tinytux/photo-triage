#!/usr/bin/env python3
"""Provision a new Proxmox worker and restore published working years."""
import json
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

from source_sync import SyncError, file_paths, inventory, same_entry

TEMPLATE = 'local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst'
STORAGE = 'vmdata'
MAC = 'BC:24:11:48:AF:CF'


class Proxmox:
    def __init__(self, remote):
        self.remote = remote
        self.ssh = ['ssh', *remote.get('ssh_options', []), '-o', 'BatchMode=yes',
                    '-o', 'ConnectTimeout=10', remote['host']]

    def command(self, args, *, data=None):
        result = subprocess.run(self.ssh + [shlex.join([str(x) for x in args])],
                                input=data if data is not None else b'', capture_output=True)
        if result.returncode:
            raise SyncError(f"Remote command failed: {args[0]}: {result.stderr.decode(errors='replace').strip()}")
        return result.stdout

    def container(self, *args, data=None):
        return self.command(['pct', 'exec', str(self.remote['container']), '--', *args], data=data)

    def transfer(self, source, members, destination, *, code=False):
        excluded = '__pycache__' if code else '.photo-triage-copy-*'
        producer = subprocess.Popen(['tar', '-C', str(source), '--format=pax', f'--exclude={excluded}', '-cf', '-', *members],
                                    stdout=subprocess.PIPE)
        try:
            result = subprocess.run(self.ssh + [shlex.join(['pct', 'exec', str(self.remote['container']), '--',
                                                           'tar', '-xf', '-', '-C', destination])],
                                    stdin=producer.stdout, capture_output=True)
        except BaseException:
            producer.kill()
            producer.wait()
            raise
        finally:
            producer.stdout.close()
        if producer.wait() or result.returncode:
            raise SyncError('File transfer failed; the partial worker was retained for inspection')

    def preflight(self, required_bytes):
        resources = json.loads(self.command(['pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json']))
        if any(int(item['vmid']) == self.remote['container'] for item in resources):
            raise SyncError(f"Container ID {self.remote['container']} is already in use; remove it separately before recreating")
        for item in resources:
            kind = item.get('type')
            if kind not in ('lxc', 'qemu'):
                continue
            path = f"/nodes/{item['node']}/{kind}/{item['vmid']}/config"
            settings = json.loads(self.command(['pvesh', 'get', path, '--output-format', 'json']))
            if any(MAC.lower() in str(value).lower() for key, value in settings.items() if key.startswith('net')):
                raise SyncError(f"MAC address {MAC} is already assigned to {kind} {item['vmid']}")
        node = self.command(['hostname', '-s']).decode().strip()
        if not node or not all(c.isalnum() or c in '-_' for c in node):
            raise SyncError('Cannot determine the Proxmox node name')
        stores = json.loads(self.command(['pvesh', 'get', f'/nodes/{node}/storage', '--output-format', 'json']))
        storage = next((s for s in stores if s.get('storage') == STORAGE and s.get('active') == 1), None)
        if not storage:
            raise SyncError(f'Proxmox storage {STORAGE} is not active')
        if storage.get('avail', 0) < required_bytes:
            raise SyncError(f'Proxmox storage {STORAGE} lacks space for the restored files and setup')
        template_path = self.command(['pvesm', 'path', TEMPLATE]).decode().strip()
        if not template_path.startswith('/'):
            raise SyncError('Cannot resolve the Proxmox template path')
        self.command(['test', '-f', template_path])
        self.command(['test', '-d', '/sys/class/net/vmbr0'])
        self.command(['bash', '-c', 'test "$(nproc)" -ge 4 && awk \'/MemTotal/ {exit !($2 >= 12582912)}\' /proc/meminfo'])

    def create(self):
        self.command(['pct', 'create', self.remote['container'], TEMPLATE, '--hostname', 'photo-triage',
                      '--unprivileged', '1', '--cores', '4', '--memory', '12288', '--swap', '1024',
                      '--rootfs', f'{STORAGE}:1024', '--features', 'nesting=1,keyctl=1',
                      '--net0', f'name=eth0,bridge=vmbr0,ip=dhcp,hwaddr={MAC}', '--onboot', '1'])
        self.command(['pct', 'start', self.remote['container']])

    def install(self, tool, web_host):
        user = self.remote['user']
        root = self.remote['tool_root']
        working = self.remote['working_root']
        # Debian's Docker packages provide the Compose v2 plugin.
        script = '''set -eu
export DEBIAN_FRONTEND=noninteractive
for attempt in $(seq 1 60); do
  if getent hosts deb.debian.org >/dev/null && getent hosts download.docker.com >/dev/null; then break; fi
  if [ "$attempt" = 60 ]; then echo 'Network or DNS is unavailable in the new container.' >&2; exit 1; fi
  sleep 2
done
apt-get update
apt-get install -y ca-certificates curl gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian %s stable\\n' "$(dpkg --print-architecture)" "$VERSION_CODENAME" > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin jq rsync python3 curl
'''
        self.container('bash', '-c', script)
        self.container('useradd', '-m', '-s', '/bin/bash', user)
        self.container('usermod', '-aG', 'docker', user)
        self.container('mkdir', '-p', root, working)
        self.transfer(tool, ['photo-triage.sh', 'docker-compose.yml', 'lib'], root, code=True)
        config = f'PHOTO_TRIAGE_BIND_ADDRESS=0.0.0.0\nPHOTO_TRIAGE_WEB_HOST={shlex.quote(web_host)}\n'
        self.container('bash', '-c', 'umask 077; cat > "$1/.photo-triage.conf"', 'setup', root, data=config.encode())
        self.container('chown', '-R', f'{user}:{user}', root, working)
        self.container('docker', 'compose', 'version')

    def restore(self, archive, year, expected):
        root = self.remote['working_root']
        stage = f'{root}/.photo-triage-recovery-{uuid.uuid4().hex}'
        self.container('mkdir', '-m', '700', stage)
        self.transfer(archive, [year], stage)
        # The same inventory implementation rejects symlinks and verifies all bytes.
        check = ('import json,sys; sys.path.insert(0,sys.argv[1]); '
                 'from source_sync import inventory; print(json.dumps(inventory(sys.argv[2])))')
        actual = json.loads(self.container('python3', '-B', '-c', check,
                                           self.remote['tool_root'] + '/lib', f'{stage}/{year}'))
        if not equal_copy(expected, actual):
            raise SyncError(f'Verification failed for {year}; the staged files were not published')
        if not equal_copy(expected, inventory(Path(archive) / year)):
            raise SyncError(f'Archive {year} changed during recovery; staged files were not published')
        self.container('chown', '-R', f"{self.remote['user']}:{self.remote['user']}", f'{stage}/{year}')
        script = 'set -eu; test ! -e "$2"; mv -T -n -- "$1" "$2"; test ! -e "$1"'
        self.container('bash', '-c', script, 'restore', f'{stage}/{year}', f'{root}/{year}')
        marker = ('import sys; sys.path.insert(0,sys.argv[1]); '
                  'from source_sync import atomic_json; atomic_json(sys.argv[2], {"published": True})')
        self.container('runuser', '-u', self.remote['user'], '--', 'python3', '-B', '-c', marker,
                       self.remote['tool_root'] + '/lib',
                       self.remote['tool_root'] + f'/snapshots/{year}/.sync-managed.json')
        self.container('rmdir', stage)


def equal_contents(left, right):
    return left.keys() == right.keys() and all(same_entry(left[p], right[p]) for p in left)


def equal_copy(left, right):
    fields = ('sha256', 'size', 'mtime_ns', 'mode')
    return left.keys() == right.keys() and all(
        all(left[p][field] == right[p][field] for field in fields) for p in left)


def recreate(coordinator, years, proxmox_factory=Proxmox):
    config = coordinator.config
    if not config.get('remote'):
        raise SyncError('Worker recreation requires a Proxmox remote profile')
    remote = dict(config['remote'])
    remote.setdefault('user', 'photo-triage')
    tool_root, working_root = Path(remote['tool_root']), Path(remote['working_root'])
    if (remote['user'] == 'root' or tool_root == Path('/') or working_root == Path('/') or
            tool_root == working_root or tool_root in working_root.parents or working_root in tool_root.parents):
        raise SyncError('Worker account and storage paths must be separate, non-root destinations')
    if not years or len(set(years)) != len(years):
        raise SyncError('Select at least one distinct published year')
    pending = sorted(coordinator.directory.glob('????.pending.json')) + sorted(
        coordinator.directory.glob('????.add.pending.json'))
    if pending:
        raise SyncError(f'{pending[0].name[:4]} has a pending transaction; complete it before recreating')
    expected = {}
    print('Checking published years and recovery state...', file=sys.stderr, flush=True)
    for year in years:
        if not year.isdigit() or len(year) != 4:
            raise SyncError('Invalid year')
        state = coordinator.state['years'].get(year)
        if not state or not state.get('finished'):
            raise SyncError(f'{year} has not been published; finish it before recreating')
        if not (coordinator.archive / year).is_dir():
            raise SyncError(f'Published archive {year} is unavailable; restore it before recreating')
        expected[year] = {}
        for entity in state['entities'].values():
            expected[year].update(file_paths(entity.get('a')))
        actual = inventory(coordinator.archive / year)
        if not equal_contents(expected[year], actual):
            raise SyncError(f'Published archive {year} differs from its saved sync state; reconcile it before recreating')
        expected[year] = actual
    host = config.get('web_host', 'localhost')
    remote_worker = proxmox_factory(remote)
    required_bytes = sum(entry['size'] for files in expected.values() for entry in files.values()) + 15 * 1024**3
    if required_bytes > 1024 * 1024**3:
        raise SyncError('Selected years exceed the replacement container disk size')
    remote_worker.preflight(required_bytes)
    print('Creating and configuring the remote worker...', file=sys.stderr, flush=True)
    remote_worker.create()
    try:
        remote_worker.install(coordinator.tool, host)
        for year in years:
            print(f'Restoring and verifying {year}...', file=sys.stderr, flush=True)
            remote_worker.restore(coordinator.archive, year, expected[year])
    except Exception as exc:
        raise SyncError(f'Recreation interrupted; the new container was retained for inspection: {exc}') from exc
    return f"Worker {remote['container']} created; restored {', '.join(years)}. Year stacks remain stopped."
