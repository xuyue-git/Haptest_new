"""Layout rules must report measured geometry, not guesses or rounding noise."""
import copy
import json
from pathlib import Path
import unittest

from haprepair.layout_consistency import ROLES, compare_layout, inspect_layout

FIXTURES = Path(__file__).parent / 'fixtures' / 'native-layout'
BUNDLE = 'org.sample.app'


def node(kind, box, text='', children=(), clickable=False, orig=None, **attributes):
    x, y, right, bottom = box
    ox, oy, oright, obottom = orig or box
    return {'attributes': dict(dict(type=kind, id='', key='', text=text, description='', enabled='true', visible='true',
            clickable=str(clickable).lower(), scrollable='false', clip='false', zIndex='0',
            backgroundColor='#00000000', bounds=f'[{x},{y}][{right},{bottom}]',
            origBounds=f'[{ox},{oy}][{oright},{obottom}]'), **attributes), 'children': list(children)}


def button(text, box, **kw):
    return node('Button', box, text, clickable=True, **kw)


def screen(children, size=(1000, 2000), windows=()):
    width, height = size
    app = node('root', (0, 0, width, height), children=[node('Column', (0, 0, width, height), children=children)],
               bundleName=BUNDLE, focused='true')
    return node('', (0, 0, width, height), children=[app, *windows])


def page(scale=1, size=(1000, 2000)):
    def box(*v):
        return tuple(round(i * scale) for i in v)
    return screen([button('返回', box(40, 100, 240, 200)), node('Text', box(300, 110, 600, 190), '标题'),
                   button('保存', box(700, 100, 900, 200)), button('同步', box(40, 400, 300, 500)),
                   node('Text', box(40, 600, 900, 660), '说明文字')], size)


def trio(**changed):
    raws = dict(phone=page(), tablet=page(.6, (2560, 1600)), **{'2in1': page(.5, (3000, 2000))})
    raws.update({('2in1' if k == 'pc' else k): v for k, v in changed.items()})
    return {role: inspect_layout(raws[role], BUNDLE) for role in ROLES}


def by_name(checks, text):
    rows = [c for c in checks if c['kind'] == 'layout' and text in c['label']]
    assert len(rows) == 1, (text, rows)
    return rows[0]


def find(raw, text):
    if raw['attributes'].get('text') == text:
        return raw
    for child in raw['children']:
        hit = find(child, text)
        if hit:
            return hit
    return None


def place(raw, text, box, orig=None):
    target = find(raw, text)['attributes']
    for field, value in (('bounds', box), ('origBounds', orig or box)):
        target[field] = f'[{value[0]},{value[1]}][{value[2]},{value[3]}]'
    return raw


class LayoutRuleTests(unittest.TestCase):
    def test_same_page_at_three_densities_is_consistent(self):
        checks = compare_layout('首页', trio())
        self.assertEqual({c['status'] for c in checks}, {'passed'})
        self.assertEqual(sum(c['kind'] == 'layout' for c in checks), 5)  # one row per control, not per rule

    def test_control_pushed_past_the_window_edge_on_one_device(self):
        row = by_name(compare_layout('首页', trio(phone=place(page(), '保存', (700, 100, 1000, 200), (700, 100, 1200, 200)))), '保存')
        self.assertEqual((row['status'], row['classification']), ('failed', 'cross_device_layout_difference'))
        self.assertEqual(row['actual']['phone']['findings'][0]['rule'], 'outside-window')
        self.assertEqual(row['actual']['phone']['findings'][0]['hidden_px'], {'right': 200})
        self.assertEqual(row['actual']['tablet']['findings'], [])

    def test_same_fault_everywhere_is_shared_not_cross_device(self):
        broken = {r: place(page(s, z), '保存', (int(z[0]*.9), 100, z[0], 200), (int(z[0]*.9), 100, z[0]+300, 200))
                  for r, s, z in (('phone', 1, (1000, 2000)), ('tablet', .6, (2560, 1600)), ('pc', .5, (3000, 2000)))}
        row = by_name(compare_layout('首页', trio(**broken)), '保存')
        self.assertEqual((row['status'], row['classification']), ('failed', 'shared_layout_issue'))

    def test_clipping_by_an_ordinary_parent_is_a_fault(self):
        raw = screen([node('Row', (0, 400, 1000, 450), clip='true', children=[button('同步', (40, 400, 300, 450), orig=(40, 400, 300, 500))])])
        rows = inspect_layout(raw, BUNDLE)['subjects']
        self.assertEqual([f['rule'] for f in rows[0]['findings']], ['clipped'])

    def test_rounding_up_to_two_pixels_is_not_a_fault(self):
        raw = place(page(), '保存', (700, 100, 900, 200), (699, 98, 901, 200))
        self.assertEqual(by_name(compare_layout('首页', trio(phone=raw)), '保存')['status'], 'passed')

    def test_collapsed_control(self):
        row = by_name(compare_layout('首页', trio(tablet=place(page(.6, (2560, 1600)), '同步', (24, 240, 180, 241)))), '同步')
        self.assertIn('collapsed', [f['rule'] for f in row['actual']['tablet']['findings']])

    def test_overlapping_controls_and_opaque_cover(self):
        row = by_name(compare_layout('首页', trio(phone=place(page(), '同步', (40, 120, 240, 200)))), '返回')
        self.assertEqual(row['actual']['phone']['findings'][0]['rule'], 'overlap')
        raw = page()
        raw['children'][0]['children'][0]['children'].append(node('Row', (0, 380, 1000, 520), backgroundColor='#FFFFFFFF'))
        row = by_name(compare_layout('首页', trio(phone=raw)), '同步')
        self.assertEqual([f['rule'] for f in row['actual']['phone']['findings']], ['covered'])

    def test_paint_order_and_transparency_decide_cover(self):
        raw = page()
        column = raw['children'][0]['children'][0]['children']
        column.append(node('Row', (0, 380, 1000, 520), backgroundColor='#00FFFFFF'))      # transparent
        column.insert(0, node('Row', (0, 380, 1000, 520), backgroundColor='#FFFFFFFF'))   # painted underneath
        self.assertEqual(by_name(compare_layout('首页', trio(phone=raw)), '同步')['status'], 'passed')
        column[0]['attributes']['zIndex'] = '5'                                           # now painted on top
        self.assertEqual(by_name(compare_layout('首页', trio(phone=raw)), '同步')['status'], 'failed')

    def test_dialog_over_the_page_is_not_an_overlap(self):
        raw = page()
        raw['children'][0]['children'].append(node('AlertDialog', (0, 0, 1000, 2000), backgroundColor='#33000000',
            children=[button('确定', (40, 400, 300, 500))]))
        self.assertTrue(all(not s['findings'] for s in inspect_layout(raw, BUNDLE)['subjects']))

    def test_order_inversion_reported_once_and_side_by_side_reflow_allowed(self):
        swapped = place(place(page(), '同步', (40, 600, 300, 700)), '说明文字', (40, 400, 900, 460))
        order = [c for c in compare_layout('首页', trio(phone=swapped)) if c['kind'] == 'order']
        self.assertEqual((len(order), order[0]['status'], len(order[0]['actual'])), (1, 'failed', 1))
        reflow = place(page(.6, (2560, 1600)), '说明文字', (800, 240, 1600, 276))
        self.assertEqual([c['status'] for c in compare_layout('首页', trio(tablet=reflow)) if c['kind'] == 'order'], ['passed'])

    def test_one_shrunken_button_stands_out_from_the_device_scale(self):
        row = [c for c in compare_layout('首页', trio(tablet=place(page(.6, (2560, 1600)), '同步', (24, 240, 180, 264)))) if c['kind'] == 'size']
        self.assertEqual((len(row), row[0]['status']), (1, 'failed'))
        self.assertEqual([r['label'] for r in row[0]['actual']], ['同步'])

    def test_missing_control_without_scrolling_evidence_fails(self):
        raw = page()
        column = raw['children'][0]['children'][0]
        column['children'] = [c for c in column['children'] if c['attributes']['text'] != '保存']
        row = by_name(compare_layout('首页', trio(phone=raw)), '保存')
        self.assertEqual((row['status'], row['classification']), ('failed', 'absent'))

    def test_docked_keyboard_is_information_not_a_fault(self):
        raw = place(page(), '说明文字', (40, 600, 900, 630), (40, 600, 900, 660))
        raw['children'].append(node('root', (0, 630, 1000, 2000), bundleName='com.huawei.hmos.inputmethod'))
        row = by_name(compare_layout('首页', trio(phone=raw)), '说明文字')
        self.assertEqual((row['status'], row['classification']), ('info', 'covered_by_keyboard'))

    def test_keyboard_that_also_shortens_the_application_window(self):
        raw = place(page(), '说明文字', (40, 600, 900, 630), (40, 600, 900, 660))
        raw['children'][0]['attributes']['bounds'] = '[0,0][1000,630]'      # recorded behaviour of the real dump
        column = raw['children'][0]['children'][0]
        column['children'].append(button('底部', (40, 1800, 300, 1900)))
        others = {}
        for role, scale, size in (('tablet', .6, (2560, 1600)), ('pc', .5, (3000, 2000))):
            others[role] = page(scale, size)
            others[role]['children'][0]['children'][0]['children'].append(button('底部', tuple(int(v*scale) for v in (40, 1800, 300, 1900))))
        column['children'].pop()                                           # fully hidden nodes are not dumped
        raw['children'].append(node('root', (0, 630, 1000, 2000), bundleName='com.huawei.hmos.inputmethod'))
        checks = compare_layout('首页', trio(phone=raw, **others))
        self.assertEqual({by_name(checks, t)['classification'] for t in ('说明文字', '底部')}, {'covered_by_keyboard'})

    def test_full_screen_dialog_under_the_status_bar_is_not_outside_the_window(self):
        def with_dialog(raw, top=0):
            app = raw['children'][0]
            width, height = [int(v) for v in app['attributes']['bounds'].split('][')[1][:-1].split(',')]
            app['attributes']['bounds'] = f'[0,{top}][{width},{height}]'
            app['children'].append(node('AlertDialog', (0, top, width, height), '删除确认', orig=(0, 0, width, height)))
            return raw
        checks = compare_layout('首页', trio(phone=with_dialog(page(), 60), tablet=with_dialog(page(.6, (2560, 1600)), 40),
                                             pc=with_dialog(page(.5, (3000, 2000)))))
        self.assertEqual(by_name(checks, '删除确认')['status'], 'passed')
        hidden = place(page(), '返回', (40, 60, 240, 100), (40, 0, 240, 100))   # an ordinary control under the bar still counts
        hidden['children'][0]['attributes']['bounds'] = '[0,60][1000,2000]'
        self.assertEqual(by_name(compare_layout('首页', trio(phone=hidden)), '返回')['status'], 'failed')

    def test_system_text_selection_menu_is_not_application_content(self):
        raw = page(.5, (3000, 2000))
        raw['children'][0]['children'].append(node('SelectOverlay', (0, 0, 3000, 2000), clickable=True, children=[
            node('SelectMenu', (20, 20, 90, 60), children=[button('全选', (20, 20, 90, 60))])]))
        self.assertEqual({c['status'] for c in compare_layout('首页', trio(pc=raw))}, {'passed'})

    def scrolling(self, names, hidden=0, scale=1):
        """A vertical scroll page; content continues `hidden` px below the visible area."""
        rows = [node('Text', (40, 100+i*100, 500, 160+i*100), name) for i, name in enumerate(names)]
        bottom = 100 + len(names)*100
        tree = screen([node('Scroll', (0, 0, 1000, bottom), children=[
            node('Column', (0, 0, 1000, bottom), orig=(0, 0, 1000, bottom+hidden), children=rows)])])
        return tree

    def test_scrolling_explains_only_controls_that_belong_past_the_visible_end(self):
        full = ['甲', '乙', '丙', '丁']
        def state(names, hidden, text):
            raws = {'phone': self.scrolling(names, hidden), 'tablet': self.scrolling(full), '2in1': self.scrolling(full)}
            return by_name(compare_layout('设置', {r: inspect_layout(raws[r], BUNDLE) for r in ROLES}), text)
        self.assertEqual(state(full[:3], 100, '丁')['classification'], 'needs_scroll_on_some_devices')
        self.assertEqual(state(['甲', '丙', '丁'], 100, '乙')['classification'], 'absent')   # later rows are visible
        self.assertEqual(state(full[:3], 6, '丁')['classification'], 'absent')              # 6 px cannot hold it

    def test_sideways_overflow_in_a_vertical_list_is_a_fault(self):
        raw = screen([node('List', (0, 0, 1000, 900), children=[
            node('ListItem', (0, 0, 1000, 200), '第一条', clickable=True),
            node('ListItem', (500, 200, 1000, 400), '第二条', clickable=True, orig=(500, 200, 1500, 400))])])
        found = {s['label']: (s['state'], [f['rule'] for f in s['findings']]) for s in inspect_layout(raw, BUNDLE)['subjects']}
        self.assertEqual(found, {'第一条': ('visible', []), '第二条': ('fault', ['outside-window'])})

    def test_dialog_clipped_away_from_the_window_edge_still_counts(self):
        raw = page()
        raw['children'][0]['children'].append(node('AlertDialog', (0, 0, 1000, 1500), '删除确认', orig=(0, 0, 1000, 2000)))
        dialog = next(s for s in inspect_layout(raw, BUNDLE)['subjects'] if s['label'] == '删除确认')
        self.assertEqual([f['rule'] for f in dialog['findings']], ['clipped'])

    def test_unreadable_geometry_never_passes(self):
        raw = page()
        find(raw, '保存')['attributes']['bounds'] = ''
        self.assertEqual(by_name(compare_layout('首页', trio(phone=raw)), '保存')['status'], 'error')
        with self.assertRaisesRegex(ValueError, '应用窗口'):
            inspect_layout(page(), 'another.bundle')
        with self.assertRaisesRegex(ValueError, '三端'):
            compare_layout('首页', {'phone': inspect_layout(page(), BUNDLE)})


class RecordedEvidenceTests(unittest.TestCase):
    def load(self, name):
        raws = {r: json.loads((FIXTURES / f'{name}-{r}.json').read_text(encoding='utf-8')) for r in ROLES}
        bundle = next(w['attributes']['bundleName'] for w in raws['phone']['children'] if 'joplinhap' in w['attributes'].get('bundleName', ''))
        return compare_layout(name, {r: inspect_layout(raws[r], bundle) for r in ROLES})

    def test_real_editor_toolbar_hides_four_buttons_on_phone_only(self):
        checks = self.load('editor')
        self.assertFalse([c for c in checks if c['status'] in ('failed', 'error')])
        review = {c['label']: c for c in checks if c['status'] == 'review'}
        self.assertEqual(set(review), {'<>', '{ }', '🔗', '🖼 图片', '📎 附件'})
        self.assertEqual(review['📎 附件']['classification'], 'needs_scroll_on_some_devices')
        self.assertEqual(review['📎 附件']['actual']['phone'], {'state': 'scrolled-out', 'hidden_px': {'right': 1044}, 'findings': []})
        self.assertEqual(review['📎 附件']['actual']['tablet']['state'], 'visible')

    def test_real_settings_text_is_explained_by_the_scroll_container(self):
        review = [c for c in self.load('settings') if c['status'] != 'passed']
        self.assertEqual(len(review), 1)
        self.assertEqual((review[0]['status'], review[0]['actual']['tablet']['state']), ('review', 'scrolled-out'))

    def test_input_tree_is_not_modified(self):
        raw = page()
        before = copy.deepcopy(raw)
        inspect_layout(raw, BUNDLE)
        self.assertEqual(raw, before)


if __name__ == '__main__':
    unittest.main()
