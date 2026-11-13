"""Python-only Proxmox deployment is tested without creating containers."""
from pathlib import Path
import sys
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from recreate_worker import Proxmox as PythonProxmox
from source_sync import SyncError


class PythonProxmoxTests(unittest.TestCase):
    def test_install_deploys_python_and_toml_without_shell_launcher(self):
        remote = {'host': 'host', 'container': 102, 'user': 'photo-triage',
                  'tool_root': '/opt/photo-triage', 'working_root': '/srv/photos'}
        worker = PythonProxmox(remote)
        calls = []
        def container(*args, **kwargs):
            calls.append((args, kwargs))
            if args[:2] == ('dpkg', '--print-architecture'): return b'amd64\n'
            if args[:2] == ('cat', '/etc/os-release'): return b'VERSION_CODENAME=trixie\n'
            return b''
        with patch.object(worker, 'container', side_effect=container), patch.object(worker, 'transfer') as transfer:
            worker.install(Path('/tmp/tool'), '192.0.2.10')
        self.assertEqual(transfer.call_args.args[1], ['photo-triage', 'docker-compose.yml', 'lib'])
        config = next(kwargs['data'] for args, kwargs in calls if args[-1] == '/opt/photo-triage/.photo-triage.toml')
        self.assertEqual(tomllib.loads(config.decode())['bind_address'], '0.0.0.0')
        self.assertEqual(tomllib.loads(config.decode())['web_host'], '192.0.2.10')
        self.assertFalse(any('bash' in args[0] and '-c' in args for args, _ in calls))

    def test_invalid_debian_release_fails_before_installing_docker(self):
        remote = {'host': 'host', 'container': 102, 'user': 'photo-triage',
                  'tool_root': '/opt/photo-triage', 'working_root': '/srv/photos'}
        worker = PythonProxmox(remote)
        def container(*args, **kwargs):
            if args[:2] == ('dpkg', '--print-architecture'): return b'amd64\n'
            if args[:2] == ('cat', '/etc/os-release'): return b'VERSION_CODENAME=bad;command\n'
            return b''
        with patch.object(worker, 'container', side_effect=container), patch.object(worker, 'transfer') as transfer:
            with self.assertRaises(SyncError): worker.install(Path('/tmp/tool'), '192.0.2.10')
        transfer.assert_not_called()


if __name__ == '__main__':
    unittest.main()
