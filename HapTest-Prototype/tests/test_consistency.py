"""Independent guards against false passes in the new business comparison."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

if importlib.util.find_spec('haprepair.consistency'):
    from haprepair.consistency import summarize, write_report
else:
    summarize = write_report = None


def runs(passed=True):
    return [{'profile': name, 'checks': [{'id': 'save', 'passed': passed,
             'expected': {'saved': True}, 'actual': {'saved': passed},
             'semantic': {'saved': passed}}]}
            for name in ('phone', 'tablet', 'desktop')]


class BusinessComparisonTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(callable(summarize), 'Business consistency oracle is not implemented')

    def test_identical_wrong_results_are_a_common_failure(self):
        result = summarize(runs(False))
        self.assertEqual(result['verdict'], 'failed')
        self.assertEqual(result['rows'][0]['classification'], 'common-failure')
        self.assertEqual(result['counts']['failed'], 3)

    def test_missing_profile_cannot_pass(self):
        result = summarize(runs()[:2])
        self.assertEqual(result['verdict'], 'incomplete')
        self.assertEqual(result['rows'][0]['classification'], 'incomplete')
        self.assertEqual(result['counts']['missing'], 1)

    def test_semantic_difference_cannot_hide_behind_local_passes(self):
        observed = runs()
        observed[1]['checks'][0]['semantic'] = {'saved': False}
        result = summarize(observed)
        self.assertEqual(result['verdict'], 'failed')
        self.assertEqual(result['rows'][0]['classification'], 'semantic-difference')

    def test_partial_failure_is_a_profile_candidate(self):
        observed = runs()
        observed[1]['checks'][0]['passed'] = False
        result = summarize(observed)
        self.assertEqual(result['rows'][0]['classification'], 'profile-failure')
        self.assertEqual(result['counts']['passed'], 2)

    def test_driver_error_and_unsupported_are_not_product_failures(self):
        observed = runs()
        observed[0].update(error='browser failed', checks=[])
        observed[1]['checks'][0].update(passed=None, status='unsupported')
        result = summarize(observed)
        self.assertEqual(result['verdict'], 'incomplete')
        self.assertEqual(result['counts']['failed'], 0)
        self.assertEqual(result['counts']['unsupported'], 1)
        self.assertEqual(result['counts']['error'], 1)

    def test_duplicate_profile_is_rejected(self):
        with self.assertRaises(ValueError):
            summarize(runs() + [runs()[0]])

    def test_failure_with_unknown_peers_is_not_platform_specific(self):
        observed = runs(False)[:1]
        result = summarize(observed)
        self.assertEqual(result['verdict'], 'failed')
        self.assertEqual(result['rows'][0]['classification'], 'observed-failure')

    def test_report_escapes_actual_data_and_rejects_outside_links(self):
        observed = runs(False)
        observed[0]['checks'][0]['actual'] = '<script>alert("x")</script>'
        observed[0]['trace'] = '../../outside.zip'
        with tempfile.TemporaryDirectory() as folder:
            result = summarize(observed)
            destination = write_report(Path(folder), result)
            html = destination.read_text(encoding='utf-8')
            self.assertIn('&lt;script&gt;', html)
            self.assertNotIn('<script>', html)
            self.assertNotIn('href="../../outside.zip"', html)
            self.assertEqual(json.loads((Path(folder) / 'report.json').read_text(encoding='utf-8'))['verdict'], 'failed')


if __name__ == '__main__':
    unittest.main()
