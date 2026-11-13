#!/usr/bin/env python3
"""Provision a new Proxmox worker and restore published working years."""
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time
import uuid

from source_sync import SyncError, file_paths, inventory, same_entry

TEMPLATE = 'local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst'
STORAGE = 'vmdata'
MAC = 'BC:24:11:48:AF:CF'


class Proxmox:
    def __init__(self, remote):
        self.remote = remote
        self.ssh = ['ssh', *remote.get('ssh_options', []), '-o', 'BatchMode=yes',
                    '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15',
                    '-o', 'ServerAliveCountMax=3', remote['host']]

    def command(self, args, *, data=None):
        result = subprocess.run(self.ssh + [shlex.join([str(x) for x in args])],
                                input=data if data is not None else b'', capture_output=True)
        if result.returncode:
            raise SyncError(f"Remote command failed: {args[0]}: {result.stderr.decode(errors='replace').strip()}")
        return result.stdout

    def container(self, *args, data=None):
        return self.command(['pct', 'exec', str(self.remote['container']), '--', *args], data=data)

    def transfer(self, source, members, destination, *, code=False):
        excludes = ['--exclude=__pycache__', '--exclude=*.pyc', '--exclude=*.sh'] if code else ['--exclude=.photo-triage-copy-*']
        producer = subprocess.Popen(['tar', '-C', str(source), '--format=pax', *excludes, '-cf', '-', *members],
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
        resource_check = ('import os,sys; '
                          'm=dict(line.split(":",1) for line in open("/proc/meminfo") if ":" in line); '
                          'available=int(m.get("MemAvailable", "0").split()[0]); '
                          'ok=(os.cpu_count() or 0)>=4 and available>=12582912; '
                          'print("Worker needs 4 CPUs and 12 GiB of available RAM", file=sys.stderr) if not ok else None; '
                          'sys.exit(0 if ok else 1)')
        self.command(['python3', '-c', resource_check])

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
        for attempt in range(60):
            try:
                self.container('getent', 'hosts', 'deb.debian.org')
                self.container('getent', 'hosts', 'download.docker.com')
                break
            except SyncError:
                if attempt == 59:
                    raise SyncError('Network or DNS is unavailable in the new container') from None
                time.sleep(2)
        self.container('env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'update')
        self.container('env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'install', '-y',
                       'ca-certificates', 'curl', 'gnupg', 'python3')
        self.container('install', '-m', '0755', '-d', '/etc/apt/keyrings')
        self.container('curl', '-fsSL', 'https://download.docker.com/linux/debian/gpg',
                       '-o', '/etc/apt/keyrings/docker.asc')
        self.container('chmod', 'a+r', '/etc/apt/keyrings/docker.asc')
        architecture = self.container('dpkg', '--print-architecture').decode().strip()
        os_release = self.container('cat', '/etc/os-release').decode()
        codename = next((line.partition('=')[2].strip('"') for line in os_release.splitlines()
                         if line.startswith('VERSION_CODENAME=')), '')
        if not architecture or not codename or not all(c.isalnum() or c in '-_' for c in architecture + codename):
            raise SyncError('Cannot determine the Debian architecture and release')
        repository = (f'deb [arch={architecture} signed-by=/etc/apt/keyrings/docker.asc] '
                      f'https://download.docker.com/linux/debian {codename} stable\n')
        self.container('python3', '-c',
                       'import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.stdin.read())',
                       '/etc/apt/sources.list.d/docker.list', data=repository.encode())
        self.container('env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'update')
        self.container('env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'install', '-y',
                       'docker-ce', 'docker-ce-cli', 'containerd.io', 'docker-buildx-plugin',
                       'docker-compose-plugin', 'rsync', 'python3', 'curl')
        self.container('useradd', '-m', '-s', '/bin/sh', user)
        self.container('usermod', '-aG', 'docker', user)
        self.container('mkdir', '-p', root, working)
        self.transfer(tool, ['photo-triage', 'docker-compose.yml', 'lib'], root, code=True)
        settings = f'bind_address = "0.0.0.0"\nweb_host = {json.dumps(web_host)}\n'
        write = ('import os,pathlib,sys; p=pathlib.Path(sys.argv[1]); '
                 'p.write_text(sys.stdin.read()); os.chmod(p,0o600)')
        self.container('python3', '-c', write, root + '/.photo-triage.toml', data=settings.encode())
        self.container('chown', '-R', f'{user}:{user}', root, working)
        self.container('docker', 'compose', 'version')

    def restore(self, archive, year, expected):
        root = self.remote['working_root']
        stage = f'{root}/.photo-triage-recovery-{uuid.uuid4().hex}'
        self.container('mkdir', '-m', '700', stage)
        self.transfer(archive, [year], stage)
        check = ('import json,sys; sys.path.insert(0,sys.argv[1]); '
                 'from source_sync import inventory; print(json.dumps(inventory(sys.argv[2])))')
        actual = json.loads(self.container('python3', '-B', '-c', check,
                                           self.remote['tool_root'] + '/lib', f'{stage}/{year}'))
        if not equal_copy(expected, actual) or not equal_copy(expected, inventory(Path(archive) / year)):
            raise SyncError(f'Verification failed for {year}; the staged files were not published')
        self.container('chown', '-R', f"{self.remote['user']}:{self.remote['user']}", f'{stage}/{year}')
        publish = ('import pathlib,sys; sys.path.insert(0,sys.argv[1]); '
                   'from handoff import _rename_new; _rename_new(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))')
        self.container('python3', '-B', '-c', publish, self.remote['tool_root'] + '/lib',
                       f'{stage}/{year}', f'{root}/{year}')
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
    pending = (sorted(coordinator.directory.glob('????.pending.json')) +
               sorted(coordinator.directory.glob('????.add.pending.json')) +
               sorted(coordinator.directory.glob('????.active.pending.json')) +
               sorted(coordinator.directory.glob('????.handoff.pending.json')))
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
