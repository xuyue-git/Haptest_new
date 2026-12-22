import importlib.util
from pathlib import Path
import sys
import unittest
import tempfile
from unittest.mock import Mock, patch, call

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
SCRIPT = ROOT / 'scripts/consistency_native_flatnotes.py'
driver = None
if SCRIPT.is_file():
    spec = importlib.util.spec_from_file_location('consistency_native_flatnotes', SCRIPT)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)


class NativeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(driver, 'Actual native adapter is not implemented')

    def test_phone_resizing_does_not_establish_a_tablet(self):
        phone = {'hw.device.name': 'pixel_8', 'hw.lcd.width': '2560',
                 'hw.lcd.height': '1600', 'hw.lcd.density': '320'}
        with self.assertRaises(ValueError):
            driver.check_profile(phone, 'tablet')
        self.assertTrue(driver.check_profile(dict(phone, **{'hw.device.name': 'pixel_tablet'}), 'tablet'))

    def test_native_coordinates_require_measured_unzoomed_frame(self):
        frame = {'x': 0, 'y': 24, 'width': 800, 'height': 1200}
        visual = {'width': 400, 'height': 600, 'offsetLeft': 0, 'offsetTop': 0, 'scale': 1}
        self.assertEqual(driver.native_point({'x': 10, 'y': 10, 'width': 100, 'height': 40}, frame, visual), (120, 84))
        with self.assertRaises(ValueError):
            driver.native_point({'x': 10, 'y': 10, 'width': 100, 'height': 40}, frame, dict(visual, height=300))

    def test_unexecuted_browser_families_are_never_passed(self):
        checks = driver.unsupported_checks()
        self.assertEqual({item['id'] for item in checks}, {'T05-resize', 'T06-inputs', 'T07-handoff'})
        self.assertTrue(all(item['passed'] is None and item['status'] == 'unsupported' for item in checks))

    def test_android_package_tokens_allow_tildes_but_not_shell_text(self):
        self.assertTrue(hasattr(driver, 'package_path'), 'Installed Android package path parser is missing')
        actual = '/data/app/~~X8uBsp3NOeqVPwtGRLyV9Q==/com.caloriebuddies.androidresearch-oxo6a1pA1GyEZ0lRWw8AgQ==/base.apk'
        self.assertEqual(driver.package_path('package:' + actual + '\r\n'), actual)
        with self.assertRaises(ValueError):
            driver.package_path('package:/data/app/base.apk;id')

    def test_no_native_delivery_evidence_stays_unknown(self):
        self.assertTrue(hasattr(driver, 'native_delivery_check'), 'Native missing-evidence classification is missing')
        check = driver.native_delivery_check([])
        self.assertIsNone(check['passed'])
        self.assertEqual(check['status'], 'error')
        self.assertTrue(driver.native_delivery_check([{'trusted_delivery': True}])['passed'])

    def test_fresh_device_installs_wrapper_before_asking_for_its_path(self):
        class FreshDevice:
            bundle = 'com.caloriebuddies.androidresearch'
            installed = False

            def command(self, *args):
                if args[:4] == ('shell', 'pm', 'list', 'packages'):
                    return ''
                if args[0] == 'install':
                    self.installed = True
                    return 'Success'
                if args[:3] == ('shell', 'pm', 'path'):
                    if not self.installed:
                        raise RuntimeError('pm path returns exit1 when package is absent')
                    return 'package:/data/app/~~token/package/base.apk'
                if args[:2] == ('shell', 'sha256sum'):
                    return driver.APK_SHA + '  /data/app/~~token/package/base.apk'
                raise AssertionError(args)

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            apk = folder / 'wrapper.apk'
            apk.write_bytes(b'qualified test APK bytes')
            with patch.object(driver, 'APK', apk), patch.object(driver, 'APK_SHA', driver.digest(apk.read_bytes())):
                result = driver.wrapper(FreshDevice(), folder)
            self.assertTrue(result['installed_by_this_run'])

    def test_booted_owned_emulator_is_stopped_after_diagnostics(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            avd_name = 'isolated-phone'
            home = folder / 'home'
            (home / (avd_name + '.avd')).mkdir(parents=True)
            (home / (avd_name + '.avd/config.ini')).write_text(
                'hw.device.name=pixel_8\nhw.lcd.width=752\nhw.lcd.height=1632\nhw.lcd.density=320\n')
            device = Mock()
            def command(*args):
                if args == ('shell', 'getprop', 'sys.boot_completed'):
                    return '1'
                if args == ('emu', 'avd', 'name'):
                    return avd_name + '\nOK'
                return 'diagnostic or stop acknowledged'
            device.command.side_effect = command
            process = Mock(pid=42)
            process.poll.return_value = None
            with patch.dict(driver.DEVICES, {'phone': (avd_name, home, 5556)}), \
                 patch.object(driver, 'short_path', side_effect=str), \
                 patch.object(driver, 'run_command', return_value=b'List of devices attached\n'), \
                 patch.object(driver.subprocess, 'Popen', return_value=process):
                with driver.emulator(device, 'phone', folder, launch=True, keep=False):
                    pass
            device.command.assert_any_call('emu', 'kill')
            commands = device.command.call_args_list
            self.assertLess(commands.index(call('shell', 'dumpsys', 'activity', 'lastanr')), commands.index(call('emu', 'kill')))


if __name__ == '__main__':
    unittest.main()
