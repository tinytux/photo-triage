"""Guide tests use fake coordinators and never start real containers."""
from contextlib import contextmanager
from pathlib import Path
import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from python_app import App, main
from source_sync import SyncError


class FakeLocations:
    def __init__(self): self.current = {'location': 'remote', 'phase': 'active'}
    @contextmanager
    def locked(self): yield self
    def status(self, year): return dict(self.current)


class AppTests(unittest.TestCase):
    def test_noninteractive_guide_prints_help_without_touching_settings(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sys.stdin, 'isatty', return_value=False), \
             patch('builtins.print'):
            self.assertEqual(main([], tool_dir=Path(tmp)), 0)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_three_workflows_share_review_operations_and_recover_from_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = MagicMock()
            coordinator.archive = Path(tmp)
            (coordinator.archive / '2026').mkdir()
            coordinator.state = {'years': {'2026': {}}}
            coordinator.scan.return_value = ([], [], [])
            coordinator.location_store = FakeLocations()
            coordinator.start_review.side_effect = SyncError('offline')
            worker = MagicMock()
            worker.call.return_value = 'ok'
            coordinator.client_factory.return_value.__enter__.return_value = worker
            # Start remote (fails), sync, inspect status, exit.
            answers = iter(['1', '1', '1', '2', '4', '1', 'y', '0', '3', '1', '1', '0', '0'])
            with patch('builtins.input', side_effect=lambda _: next(answers)), patch('builtins.print'):
                App(coordinator).guide()
            coordinator.start_review.assert_called_once_with('2026', 'remote', browser=True)
            coordinator.sync_review.assert_called_once_with('2026')
            worker.call.assert_called_once_with('command', command='status', args=[])

    def test_local_and_remote_workflows_dispatch_and_return_to_top(self):
        for location, choice in (('local', '1'), ('remote', '2')):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as tmp:
                coordinator = MagicMock()
                coordinator.archive = Path(tmp)
                (coordinator.archive / '2026').mkdir()
                coordinator.state = {'years': {'2026': {}}}
                coordinator.scan.return_value = ([], [], [])
                coordinator.location_store = FakeLocations()
                coordinator.location_store.current['location'] = location
                worker = MagicMock()
                worker.call.return_value = 'ok'
                coordinator.client_factory.return_value.__enter__.return_value = worker
                # Start, pause and sync; finish; inspect; return from each menu.
                answers = iter(['1', '1', '1', choice, '3', '1', '4', '1', 'y', '0',
                                '2', '1', '1', 'y', '0', '3', '1', '1', '0', '0'])
                with patch('builtins.input', side_effect=lambda _: next(answers)), patch('builtins.print'):
                    App(coordinator).guide()
                coordinator.start_review.assert_called_once_with('2026', location, browser=True)
                coordinator.pause_review.assert_called_once_with('2026')
                coordinator.sync_review.assert_called_once_with('2026')
                coordinator.finish_review.assert_called_once_with('2026')
                worker.call.assert_called_once_with('command', command='status', args=[])

    def test_recreate_is_available_without_scanning_sources(self):
        coordinator = MagicMock()
        coordinator.state = {'years': {'2026': {'finished': True}}}
        coordinator.profile = {'remote': {'container': 102}}
        locations = MagicMock()
        locations.status.return_value = {'location': 'remote', 'phase': 'finished'}
        coordinator.location_store.locked.return_value.__enter__.return_value = locations
        answers = iter(['3', '2', '2026', 'y', '0', '0'])
        with patch('builtins.input', side_effect=lambda _: next(answers)), patch('builtins.print'), \
             patch('python_app.recreate', return_value='done') as run:
            App(coordinator).guide()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[:2], (coordinator, ['2026']))
        coordinator.scan.assert_not_called()
        locations.set_phase.assert_called_once_with('2026', 'finished', published=True)

    def test_executable_opens_three_workflows_before_requesting_a_year(self):
        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool, archive, phone, state = (root / name for name in ('tool', 'archive', 'phone', 'state'))
            for path in (tool, archive, phone, state): path.mkdir()
            shutil.copy(project / 'photo-triage', tool)
            shutil.copytree(project / 'lib', tool / 'lib', ignore=shutil.ignore_patterns('*.sh', '__pycache__', '*.pyc'))
            (tool / '.photo-triage.toml').write_text('sync_config = "profile.json"\n')
            (tool / 'profile.json').write_text(json.dumps({'version': 1, 'archive_root': str(archive),
                'working_root': str(tool / 'working'), 'state_root': str(state),
                'sources': [{'id': 'phone', 'path': str(phone)}]}))
            master, slave = pty.openpty()
            process = subprocess.Popen([str(tool / 'photo-triage')], stdin=slave, stdout=slave, stderr=slave)
            os.close(slave)
            output = bytearray()
            try:
                os.write(master, b'0\n')
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([master], [], [], 0.1)
                    if ready:
                        try: block = os.read(master, 8192)
                        except OSError: break
                        if not block: break
                        output.extend(block)
                    elif process.poll() is not None: break
                self.assertEqual(process.wait(timeout=2), 0, output.decode())
            finally:
                os.close(master)
                if process.poll() is None:
                    process.kill(); process.wait()
            text = output.decode()
            self.assertIn('1) Review photos', text)
            self.assertIn('2) Publish and recover', text)
            self.assertIn('3) Manage the installation', text)
            self.assertNotIn('Year:', text)


if __name__ == '__main__':
    unittest.main()
