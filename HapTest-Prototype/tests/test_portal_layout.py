"""Workbench layout results are derived after validation and never alter the content report."""
import json
from pathlib import Path
import unittest

from haprepair import layout_consistency, layout_report, portal_consistency as portal
from tests import test_portal_consistency as base


class PortalLayoutTests(unittest.TestCase):
    def setUp(self):
        self.helper = base.DynamicPortalTests()      # composition: do not inherit and rerun its tests
        self.helper.setUp()
        self.addCleanup(self.helper.doCleanups)
        self.directory = self.helper.directory
        self.run_record = {'id': 'r', 'output': str(self.directory.parent)}

    def finish(self, report):
        (self.directory / 'report.json').write_text(json.dumps(report), encoding='utf-8')
        return portal.finish_values(self.run_record, 0)

    def test_finished_run_gets_a_bound_layout_report(self):
        before = self.helper.fixture(3)
        values = self.finish(before)
        self.assertEqual(values['phase'], 'awaiting_review')
        self.assertEqual(json.loads((self.directory / 'report.json').read_text(encoding='utf-8')), before)
        saved = layout_report.read_layout_report(self.directory)
        self.assertEqual(saved['report_sha256'], values['reportSha256'])
        public = portal.public_values(self.run_record)['layout']
        # The fixture stacks its three texts on one spot, on all three devices.
        self.assertEqual((public['verdict'], public['controls'], public['counts']['failed']), ('failed', 3, 2))
        self.assertEqual({row['classification'] for row in public['findings']}, {'shared_layout_issue'})
        self.assertEqual(public['url'], '/artifacts/r/consistency/layout.json')

    def test_stale_or_edited_layout_report_is_not_shown(self):
        self.finish(self.helper.fixture(1))
        path = self.directory / 'layout.json'
        saved = json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps(dict(saved, report_sha256='0'*64)), encoding='utf-8')
        self.assertNotIn('layout', portal.public_values(self.run_record))
        path.write_text(json.dumps(dict(saved, verdict='failed')), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '重算'):
            layout_report.read_layout_report(self.directory)

    def test_layout_failure_does_not_discard_a_valid_content_report(self):
        from unittest.mock import patch
        with patch.object(layout_consistency, 'build_layout_report', side_effect=ValueError('需要唯一且有边界的应用窗口')):
            values = self.finish(self.helper.fixture(1))
        self.assertEqual((values['phase'], values['verdict']), ('awaiting_review', 'passed'))
        self.assertIn('布局检查未完成', values['stageMessage'])
        self.assertNotIn('layout', portal.public_values(self.run_record))


if __name__ == '__main__':
    unittest.main()
