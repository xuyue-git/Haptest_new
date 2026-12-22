from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from stage6_native_qualify import qualification_passed


class NativeQualificationTests(unittest.TestCase):
    def packet(self):
        return {'case': 'calculator-divide-zero', 'passed': False,
                'source_unchanged': True, 'loaded_source_matches': True,
                'errors': ['[big.js] Division by zero'],
                'actual': {'controls': dict.fromkeys(('addition', 'decimal', 'division', 'sign'), True)}}

    def test_original_requires_observed_defect_and_all_declared_controls(self):
        packet = self.packet()
        self.assertTrue(qualification_passed(packet, 'original', True))
        for change in ({'passed': True}, {'errors': []}, {'harness_error': 'lost connection'},
                       {'errors': ['another error']}, {'source_unchanged': False},
                       {'loaded_source_matches': False}, {'actual': {'controls': {}}}):
            with self.subTest(change=change):
                self.assertFalse(qualification_passed(dict(packet, **change), 'original', True))
        self.assertFalse(qualification_passed(packet, 'original', False))

    def test_reference_requires_business_and_native_success_without_errors(self):
        packet = dict(self.packet(), passed=True, errors=[])
        self.assertTrue(qualification_passed(packet, 'reference', True))
        packet['actual']['controls']['decimal'] = False
        self.assertFalse(qualification_passed(packet, 'reference', True))

    def test_missing_health_control_or_wrong_case_is_rejected(self):
        packet = self.packet()
        del packet['actual']['controls']['sign']
        self.assertFalse(qualification_passed(packet, 'original', True))
        packet = self.packet()
        packet['case'] = 'unknown'
        self.assertFalse(qualification_passed(packet, 'original', True))


if __name__ == '__main__':
    unittest.main()
