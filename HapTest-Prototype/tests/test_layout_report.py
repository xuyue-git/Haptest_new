"""Button labels are checked on the real pixels, because the tree keeps the text even when nothing is painted."""
import json
from pathlib import Path
import unittest

from PIL import Image
from haprepair import layout_consistency, layout_report

FIXTURES = Path(__file__).parent / 'fixtures/button-labels'


class PaintedLabelTests(unittest.TestCase):
    def test_real_button_crops(self):
        cases = json.loads((FIXTURES / 'cases.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(len(cases), 18)
        for case in cases:
            with self.subTest(case['file'], text=case['text']):
                with Image.open(FIXTURES / case['file']) as crop:
                    self.assertEqual(layout_report.painted_label(crop, case['text'], case['backgroundColor'])['state'], case['expected'])

    def test_narrow_glyphs_are_never_accused(self):
        blank = Image.new('RGB', (120, 90), '#1F58B8')
        for text in ('I', '|', '…', '', ' '):
            self.assertEqual(layout_report.painted_label(blank, text, '#FF1F58B8')['state'], 'not-measured')

    def rows(self, **states):
        screens = {}
        for role in layout_consistency.ROLES:
            screens[role] = [dict(identity='a', label='保存', state=states.get(role, 'painted'), ink_width=0.0),
                             dict(identity='b', label='搜索', state='painted', ink_width=.8)]
        return layout_report.compare_labels('设置', screens)

    def test_classification(self):
        everywhere = self.rows(phone='missing', tablet='missing', **{'2in1': 'missing'})
        self.assertEqual([(r['kind'], r['status'], r['classification']) for r in everywhere], [('label', 'failed', 'shared_layout_issue')])
        one = self.rows(phone='missing')
        self.assertEqual([(r['status'], r['classification'], r['label']) for r in one], [('failed', 'cross_device_layout_difference', '保存')])
        self.assertIn('手机', one[0]['detail'])
        self.assertNotIn('平板', one[0]['detail'])
        unsure = self.rows(tablet='unconfirmed')
        self.assertEqual([(r['status'], r['classification']) for r in unsure], [('info', 'insufficient_evidence')])
        self.assertEqual([(r['status'], r['classification']) for r in self.rows()], [('passed', 'consistent')])

    def test_unseen_device_leaves_the_scope_open(self):
        # Two devices confirmed, the third capture out of step: neither "shared" nor "cross-device" is established.
        for third in ('unconfirmed', 'not-measured'):
            with self.subTest(third):
                row, = self.rows(phone='missing', tablet=third, **{'2in1': 'missing'})
                self.assertEqual((row['status'], row['classification']), ('failed', 'scope_undetermined'))
                self.assertIn('平板证据不足', row['detail'])
        screens = {r: [dict(identity='a', label='保存', state='missing', ink_width=0.0)] for r in ('phone', '2in1')}
        row, = layout_report.compare_labels('设置', dict(screens, tablet=[]))
        self.assertEqual(row['classification'], 'scope_undetermined')
        self.assertEqual(layout_report.compare_labels('空', {r: [] for r in layout_consistency.ROLES}), [])

    def test_screenshot_of_another_size_is_not_judged(self):
        raw = {'attributes': {'bounds': '[0,0][200,300]'}, 'children': []}
        with self.assertRaisesRegex(ValueError, '尺寸'):
            layout_report.inspect_labels(Image.new('RGB', (100, 300)), raw, dict(subjects=[]))


if __name__ == '__main__':
    unittest.main()
