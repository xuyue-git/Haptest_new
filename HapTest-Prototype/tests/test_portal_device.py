"""Only the known private profile may be started or reused by the portal."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from haprepair.portal_device import EMULATOR, PROFILE_NAME, device_lease, validate_inventory, validate_profile


class PortalDeviceGuards(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows private phone startup')
    def test_reused_private_guest_does_not_attribute_old_startup_logs(self):
        from haprepair import portal_device as helper
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); deployed = root/'deployed'
            tool = root/'tool.exe'; tool.touch()
            process = dict(ProcessId=42, ExecutablePath=str(tool),
                CommandLine=f'"{tool}" -hvd {PROFILE_NAME} -path "{deployed}" -hdcport 15557')
            def command(argv, output, label, **kwargs):
                value = 'HAPTEST_HARMONY_READY' if label.startswith('shell-') else '21' if label == 'api' else 'No Error'
                return {'returncode':0,'stdout':value}
            with patch.object(helper, 'validate_profile', return_value=deployed), \
                    patch.object(helper, 'EMULATOR', tool), patch.object(helper, 'HDC', tool), \
                    patch.object(helper, '_inventory', return_value={'processes':[process], 'portOwners':[42], 'freeMiB':100}), \
                    patch.object(helper, 'KernelPanicWatch') as watch, \
                    patch.object(helper.subprocess, 'Popen') as launch, patch.object(helper, '_command', side_effect=command):
                observed = helper.ensure_device(root/'output')
            self.assertTrue(observed['ready'])
            self.assertFalse(observed['startedHere'])
            watch.assert_not_called(); launch.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows private phone startup')
    def test_new_kernel_panic_stops_private_startup_without_device_commands(self):
        from haprepair import portal_device as helper
        from haprepair.emulator_diagnostics import MARKER
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); deployed = root/'deployed'
            profile = deployed/PROFILE_NAME; profile.mkdir(parents=True)
            tool = root/'tool.exe'; tool.touch()
            child = Mock(pid=42); child.poll.return_value = None
            def launch(*args, **kwargs):
                (profile/'kernel.log').write_text(datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S.%f')+' '+MARKER+'\n', encoding='utf-8')
                return child
            with patch.object(helper, 'validate_profile', return_value=deployed), \
                    patch.object(helper, 'EMULATOR', tool), patch.object(helper, 'HDC', tool), \
                    patch.object(helper, '_inventory', return_value={'processes':[], 'portOwners':[], 'freeMiB':4000}), \
                    patch.object(helper.subprocess, 'Popen', side_effect=launch), \
                    patch.object(helper, '_command', return_value={'returncode':0,'stdout':''}) as command, \
                    patch.object(helper.time, 'monotonic', side_effect=[0,0,151]), patch.object(helper.time, 'sleep'):
                with self.assertRaisesRegex(RuntimeError, 'IO-APIC'):
                    helper.ensure_device(root/'output')
            command.assert_not_called()
            child.terminate.assert_not_called(); child.kill.assert_not_called()
            import json
            event = json.loads((root/'output/kernel-panic.json').read_text(encoding='utf-8'))
            self.assertEqual(event['code'], 'io-apic-timer-kernel-panic')
            self.assertFalse(json.loads((root/'output/device.json').read_text(encoding='utf-8'))['ready'])

    @unittest.skipUnless(os.name == 'nt', 'Windows private phone startup')
    def test_old_panic_does_not_block_fresh_private_readiness(self):
        from haprepair import portal_device as helper
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); deployed = root/'deployed'
            profile = deployed/PROFILE_NAME; profile.mkdir(parents=True)
            old = datetime.now().astimezone()-timedelta(days=1)
            (profile/'kernel.log').write_text(old.strftime('%Y-%m-%d %H:%M:%S.%f')+" Kernel panic - not syncing: IO-APIC + timer doesn't work!\n", encoding='utf-8')
            tool = root/'tool.exe'; tool.touch()
            process = dict(ProcessId=42, ExecutablePath=str(tool),
                CommandLine=f'"{tool}" -hvd {PROFILE_NAME} -path "{deployed}" -hdcport 15557')
            def command(argv, output, label, **kwargs):
                value = 'HAPTEST_HARMONY_READY' if label.startswith('shell-') else '21' if label == 'api' else 'No Error'
                return {'returncode':0,'stdout':value}
            with patch.object(helper, 'validate_profile', return_value=deployed), \
                    patch.object(helper, 'EMULATOR', tool), patch.object(helper, 'HDC', tool), \
                    patch.object(helper, '_inventory', side_effect=[{'processes':[], 'portOwners':[], 'freeMiB':4000},
                        {'processes':[process], 'portOwners':[42], 'freeMiB':3000}]), \
                    patch.object(helper.subprocess, 'Popen', return_value=Mock(pid=42)), \
                    patch.object(helper, '_command', side_effect=command):
                observed = helper.ensure_device(root/'output')
            self.assertTrue(observed['ready'])
            self.assertFalse((root/'output/kernel-panic.json').exists())

    def process(self, deployed, pid=42):
        return {'ProcessId': pid, 'ExecutablePath': str(EMULATOR),
                'CommandLine': f'"{EMULATOR}" -hvd {PROFILE_NAME} -path "{deployed}" -imageRoot C:/sdk -hdcport 15557'}

    def test_reuse_requires_the_exact_profile_and_port_owner(self):
        deployed = Path('C:/private/deployed')
        process = self.process(deployed)
        found = validate_inventory({'processes': [process], 'portOwners': [42], 'freeMiB': 100}, deployed)
        self.assertEqual(found['ProcessId'], 42)  # Existing guest needs no new allocation.
        process['CommandLine'] = process['CommandLine'].replace(PROFILE_NAME, 'User_Phone')
        with self.assertRaises(RuntimeError):
            validate_inventory({'processes': [process], 'portOwners': [42], 'freeMiB': 8000}, deployed)

    def test_foreign_listener_and_duplicate_private_processes_are_rejected(self):
        deployed = Path('C:/private/deployed')
        with self.assertRaises(RuntimeError):
            validate_inventory({'processes': [], 'portOwners': [91], 'freeMiB': 8000}, deployed)
        with self.assertRaises(RuntimeError):
            validate_inventory({'processes': [self.process(deployed, 42), self.process(deployed, 43)],
                                'portOwners': [], 'freeMiB': 8000}, deployed)

    def test_insufficient_memory_blocks_new_launch_without_changing_host(self):
        deployed = Path('C:/private/deployed')
        with self.assertRaises(RuntimeError):
            validate_inventory({'processes': [], 'portOwners': [], 'freeMiB': 500}, deployed)
        self.assertIsNone(validate_inventory({'processes': [], 'portOwners': [], 'freeMiB': 4000}, deployed))

    def test_alias_and_profile_identity_must_match_before_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            expected = root / 'owned'
            profile = expected / 'deployed' / PROFILE_NAME
            profile.mkdir(parents=True)
            config = profile / 'config.ini'
            config.write_text(f'name={PROFILE_NAME}\nhw.cpu.ncore=2\nhmApiVersion=21\ndeviceType=phone\n', encoding='utf-8')
            self.assertEqual(validate_profile(expected, expected), expected / 'deployed')
            with self.assertRaises(RuntimeError):
                validate_profile(root / 'elsewhere', expected)
            config.write_text('name=User_Phone\nhw.cpu.ncore=4\n', encoding='utf-8')
            with self.assertRaises(RuntimeError):
                validate_profile(expected, expected)

    def test_device_lock_excludes_other_processes_and_releases_after_owner_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / 'phone.lock'
            code = ('from pathlib import Path; from haprepair.portal_device import device_lease; '
                    'import sys; lease=device_lease(Path(sys.argv[1])); lease.__enter__(); lease.__exit__(None,None,None)')
            env = dict(os.environ, PYTHONIOENCODING='utf-8')
            with device_lease(lock):
                competing = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(lock)], capture_output=True, env=env)
                self.assertNotEqual(competing.returncode, 0)
                self.assertIn('another test', competing.stderr.decode('utf-8'))
            released = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(lock)], capture_output=True, env=env)
            self.assertEqual(released.returncode, 0, released.stderr)

    def test_supervisor_cleans_live_child_if_metadata_write_fails(self):
        from scripts import portal_native_job as worker
        with tempfile.TemporaryDirectory() as tmp:
            child = Mock(pid=123456)
            child.poll.return_value = None
            child.wait.return_value = 0
            with patch.object(worker.subprocess, 'Popen', return_value=child), \
                    patch.object(worker.subprocess, 'run'), \
                    patch.object(worker, 'write_json', side_effect=OSError('metadata unavailable')):
                with self.assertRaises(OSError):
                    worker.supervise_native(['never-executed'], Path(tmp), {})
            child.wait.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
