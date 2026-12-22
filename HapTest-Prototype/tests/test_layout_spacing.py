"""Touching buttons are reported for a person to judge; normal gaps, list rows and real overlaps are not."""
import json
from pathlib import Path
import unittest

from haprepair.layout_consistency import ROLES, inspect_layout
from haprepair.layout_spacing import compare_spacing, inspect_spacing
from tests.test_layout_consistency import BUNDLE, button, node, screen

FIXTURES = Path(__file__).parent / 'fixtures/native-layout'
FILL = dict(backgroundColor='#FFEEF1F5')


def bar(gap, count=3, rows=1, **kw):
    """Filled buttons of 100 x 60 px, `gap` px apart in both directions."""
    style = dict(FILL, **kw)
    return screen([button(f'按钮{r*count+i}', (40+i*(100+gap), 400+r*(60+gap), 140+i*(100+gap), 460+r*(60+gap)), **style)
                   for r in range(rows) for i in range(count)])


def spacing(raw, bundle=BUNDLE):
    return inspect_spacing(raw, inspect_layout(raw, bundle))


def rows(**raws):
    return compare_spacing('编辑', {r: spacing(raws['pc' if r == '2in1' else r]) for r in ROLES})


class SpacingTests(unittest.TestCase):
    def test_gap_threshold(self):
        for gap, expected in ((0, 2), (1, 2), (2, 2), (3, 0), (6, 0), (21, 0), (-3, 2)):
            with self.subTest(gap=gap):
                self.assertEqual(len(spacing(bar(gap))['pairs']), expected)

    def test_wrapped_rows_touch_vertically_but_corners_do_not_count(self):
        pairs = spacing(bar(0, count=2, rows=2))['pairs']
        self.assertEqual(sorted(p['direction'] for p in pairs), ['horizontal', 'horizontal', 'vertical', 'vertical'])

    def test_overlap_is_left_to_its_own_rule(self):
        raw = bar(-30)
        self.assertEqual(spacing(raw)['pairs'], [])
        self.assertTrue(any(f['rule'] == 'overlap' for s in inspect_layout(raw, BUNDLE)['subjects'] for f in s['findings']))

    def test_only_filled_buttons_are_judged(self):
        self.assertEqual(spacing(bar(0, backgroundColor='#00000000')), dict(buttons=[], pairs=[]))
        listing = screen([node('ListItem', (0, 100+i*80, 1000, 180+i*80), f'笔记{i}', clickable=True, **FILL) for i in range(4)])
        self.assertEqual(spacing(listing), dict(buttons=[], pairs=[]))

    def test_dialog_button_over_the_page_is_not_a_neighbour(self):
        raw = screen([button('页面', (40, 400, 140, 460), **FILL),
                      node('Dialog', (140, 300, 800, 700), children=[button('确定', (140, 400, 240, 460), **FILL)])])
        self.assertEqual(spacing(raw)['pairs'], [])

    def test_partly_hidden_button_is_not_measured(self):
        raw = screen([button('左', (800, 400, 900, 460), **FILL), button('右', (900, 400, 1000, 460), orig=(900, 400, 1060, 460), **FILL)])
        self.assertEqual(len(spacing(raw)['buttons']), 1)

    def test_classification(self):
        shared, = rows(phone=bar(0), tablet=bar(0), pc=bar(1))
        self.assertEqual((shared['kind'], shared['status'], shared['classification'], shared['label']),
                         ('spacing', 'review', 'shared_layout_issue', '按钮0、按钮1、按钮2'))
        some, = rows(phone=bar(0), tablet=bar(13), pc=bar(12))
        self.assertEqual((some['status'], some['classification']), ('review', 'cross_device_layout_difference'))
        self.assertIn('手机', some['detail'])
        self.assertNotIn('平板', some['detail'])
        self.assertEqual(some['actual']['tablet'], dict(state='separate', buttons=3, touching_pairs=0))
        unsure, = rows(phone=bar(0), tablet=bar(0), pc=bar(0, count=1))
        self.assertEqual(unsure['classification'], 'scope_undetermined')
        self.assertIn('电脑可比较的按钮不足两个', unsure['detail'])
        normal, = rows(phone=bar(21), tablet=bar(13), pc=bar(12))
        self.assertEqual((normal['status'], normal['classification']), ('passed', 'consistent'))
        self.assertEqual(rows(phone=bar(0, count=1), tablet=bar(0, count=1), pc=bar(0, count=1)), [])

    def test_separate_groups_are_reported_separately(self):
        raw = screen([button(t, box, **FILL) for t, box in (('甲', (0, 100, 100, 160)), ('乙', (100, 100, 200, 160)),
                                                            ('丙', (0, 500, 100, 560)), ('丁', (100, 500, 200, 560)))])
        self.assertEqual([r['label'] for r in rows(phone=raw, tablet=raw, pc=raw)], ['甲、乙', '丙、丁'])

    def test_missing_device_is_refused(self):
        with self.assertRaisesRegex(ValueError, '三端'):
            compare_spacing('编辑', {'phone': spacing(bar(0))})

    def test_recorded_editor_pages(self):
        before = json.loads((FIXTURES / 'editor-phone.json').read_text(encoding='utf-8'))
        self.assertEqual(spacing(before, 'cn.lancenas.joplinhap.haptest20261207dualmodel')['pairs'], [])
        after = spacing(json.loads((FIXTURES / 'editor-phone-touching.json').read_text(encoding='utf-8')), 'cn.lancenas.joplinhap.haptest20261217model')
        touching = {p[k] for p in after['pairs'] for k in ('first', 'second')}
        self.assertEqual([b['label'] for b in after['buttons'] if b['identity'] in touching],
                         ['B', 'I', 'S', 'H', '• 列表', '☑ 待办', '<>', '{ }', '🔗', '🖼 图片', '📎 附件'])


if __name__ == '__main__':
    unittest.main()
