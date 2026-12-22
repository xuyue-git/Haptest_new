"""Three independent Harmony targets, barrier execution and non-vacuous oracles."""
import importlib.util
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/three_device_joplin.py'


class ThreeDeviceContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if SCRIPT.is_file():
            spec = importlib.util.spec_from_file_location('three_device_joplin', SCRIPT)
            cls.driver = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.driver)
        else:
            cls.driver = None

    def setUp(self):
        self.assertIsNotNone(self.driver, 'Three-device runner is missing')

    def test_three_roles_require_distinct_targets_and_actual_matching_types(self):
        devices = {role: {'target': f'127.0.0.1:{5555 + i * 2}', 'api': '21', 'deviceType': role}
                   for i, role in enumerate(('phone', 'tablet', '2in1'))}
        self.driver.validate_devices(devices)
        devices['tablet']['target'] = devices['phone']['target']
        with self.assertRaises(ValueError):
            self.driver.validate_devices(devices)
        devices['tablet']['target'] = '127.0.0.1:5557'
        devices['2in1']['deviceType'] = 'phone'
        with self.assertRaises(ValueError):
            self.driver.validate_devices(devices)

    def test_identical_wrong_content_is_failure_not_consistency_success(self):
        expected = {'title': 'Test', 'body': 'Expected'}
        actual = {role: {'title': 'Test', 'body': 'Wrong'} for role in ('phone', 'tablet', '2in1')}
        result = self.driver.compare_content(expected, actual)
        self.assertTrue(result['same_across_devices'])
        self.assertEqual(result['status'], 'failed')

    def test_missing_observation_is_error_and_exact_full_content_is_required(self):
        expected = {'title': 'Test', 'body': 'First\nSecond'}
        actual = {role: dict(expected) for role in ('phone', 'tablet', '2in1')}
        self.assertEqual(self.driver.compare_content(expected, actual)['status'], 'passed')
        actual['tablet'] = None
        self.assertEqual(self.driver.compare_content(expected, actual)['status'], 'error')
        with self.assertRaises(ValueError):
            self.driver.compare_content({}, actual)

    def test_barrier_waits_for_every_role_before_next_step(self):
        events, lock = [], threading.Lock()
        roles = ('phone', 'tablet', '2in1')
        def first(role):
            with lock:
                events.append(('first', role))
            return role
        def second(role):
            with lock:
                self.assertEqual({r for step, r in events if step == 'first'}, set(roles))
                events.append(('second', role))
            return role
        result = self.driver.execute_barriers(roles, [('first', first), ('second', second)])
        self.assertEqual(len(result), 2)
        self.assertEqual(result[-1]['status'], 'completed')

    def test_failed_phase_retains_all_results_and_stops_following_actions(self):
        called = []
        def first(role):
            if role == 'tablet':
                raise ValueError('missing real control')
            return role
        result = self.driver.execute_barriers(('phone', 'tablet', '2in1'),
                                              [('first', first), ('second', lambda role: called.append(role))])
        self.assertEqual(called, [])
        self.assertEqual(len(result[0]['results']), 3)
        self.assertEqual(result[0]['status'], 'error')

    def test_ime_consent_overlay_is_not_a_ready_application_field(self):
        overlay = {'nodes': [
            {'key': 'Paf.Permission.button_cancel', 'type': 'Button', 'text': '取消'},
            {'key': 'Paf.Permission.button_confirm', 'type': 'Button', 'text': '同意'}]}
        self.assertTrue(self.driver.input_onboarding_present(overlay))
        self.assertFalse(self.driver.input_onboarding_present({'nodes': [
            {'key': 'ordinary', 'type': 'Button', 'text': '同意'}]}))

    def test_background_ime_window_does_not_block_focused_app(self):
        nodes = [{'key': 'Paf.Permission.button_' + name, 'type': 'Button',
                  'text': text, 'window_focused': False}
                 for name, text in [('cancel', '取消'), ('confirm', '同意')]]
        self.assertFalse(self.driver.input_onboarding_present({'nodes': nodes}))
        for node in nodes:
            node['window_focused'] = True
        self.assertTrue(self.driver.input_onboarding_present({'nodes': nodes}))

    def test_reopen_records_content_not_observation_envelope(self):
        runner = self.driver.PilotRunner.__new__(self.driver.PilotRunner)
        runner.fixture = {'title': 'unique', 'body': 'exact body'}
        runner.result = {}
        runner.wait, runner.tap, runner.persist = Mock(), Mock(), Mock()
        runner.observe_editor_content = Mock(return_value=(
            dict(runner.fixture), {'nodes': [], 'evidence': 'first.json'},
            {'nodes': [], 'evidence': 'last.json', 'screenshot': 'native.png'}))
        self.assertEqual(runner.reopen(), runner.fixture)
        self.assertEqual(runner.result['final_content'], runner.fixture)
        self.assertEqual(runner.result['final_screenshot'], 'native.png')
        self.assertEqual(runner.result['verdict'], 'passed')

    def test_portal_runs_with_same_leaf_have_unique_note_titles(self):
        first = self.driver.note_fixture(Path('out/portal-runs/first/three-device'))
        second = self.driver.note_fixture(Path('out/portal-runs/second/three-device'))
        self.assertNotEqual(first['title'], second['title'])
        self.assertEqual(first, self.driver.note_fixture(Path('out/portal-runs/first/three-device')))

    def test_new_note_must_be_empty_before_existing_data_can_be_replaced(self):
        runner = self.driver.PilotRunner.__new__(self.driver.PilotRunner)
        runner.button = Mock()
        runner.observe_editor_content = Mock(return_value=(
            {'title': 'existing user note', 'body': 'preserve this'}, {}, {}))
        with self.assertRaisesRegex(RuntimeError, 'empty'):
            runner.new_note()
        runner.observe_editor_content.return_value = ({'title': '无标题', 'body': ''}, {}, {})
        self.assertTrue(runner.new_note())


if __name__ == '__main__':
    unittest.main()
