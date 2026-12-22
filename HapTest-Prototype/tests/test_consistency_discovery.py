import copy
import unittest

from haprepair.consistency_discovery import (
    inspect_ui, compare_checkpoint, navigation_candidates, freeze_plan, validate_plan,
)


def node(key='answer', text='42', **kwargs):
    return dict(key=key, match='id', type='Text', text=text, description='',
                clickable=False, enabled=True, visible=True, rect={}, path='root/0', **kwargs)


def trio(nodes=None):
    return {r: dict(nodes=copy.deepcopy(nodes if nodes is not None else [node()]),
                    viewport={'width': 300, 'height': 600}, foreground_verified=True,
                    screenshot=r + '/screen.png', evidence=r + '/evidence.json')
            for r in ('phone', 'tablet', '2in1')}


class DiscoveryTests(unittest.TestCase):
    def test_distinct_apps_generate_actual_content(self):
        calculator = compare_checkpoint('首页', trio())
        music = compare_checkpoint('首页', trio([node('album', 'Symphony')]))
        self.assertTrue(all(c['status'] == 'passed' for c in calculator + music))
        self.assertNotEqual([c['name'] for c in calculator], [c['name'] for c in music])
        self.assertIn('42', calculator[0]['name'])
        self.assertEqual(len(calculator), 3)

    def test_stable_id_swapped_text_and_missing(self):
        obs = trio([node('one', 'Alpha'), node('two', 'Beta')])
        obs['phone']['nodes'][0]['text'] = 'Beta'
        obs['phone']['nodes'][1]['text'] = 'Alpha'
        rows = compare_checkpoint('首页', obs)
        self.assertEqual(sum(c['status'] == 'failed' and c['kind'] == 'text' for c in rows), 2)
        obs['phone']['nodes'].pop()
        self.assertTrue(any(c['status'] == 'failed' and c['kind'] == 'presence'
                            for c in compare_checkpoint('首页', obs)))

    def test_layout_adaptation_does_not_fail(self):
        obs = trio()
        obs['phone']['viewport'] = {'width': 900, 'height': 900}
        obs['phone']['nodes'][0].update(rect={'x': 90, 'width': 800}, type='CustomText', path='root/9')
        self.assertTrue(all(c['status'] == 'passed' for c in compare_checkpoint('首页', obs)))

    def test_ambiguity_never_passes(self):
        obs = trio([dict(node(), clickable=True), dict(node(), clickable=True)])
        self.assertTrue(inspect_ui(obs['phone'])['ambiguous'])
        self.assertTrue(all(c['status'] == 'error' for c in compare_checkpoint('重复', obs)))
        obs = trio()
        for ev in obs.values():
            ev['nodes'] = [dict(node(), key='root/0', match='structural-path', clickable=True),
                           dict(node(), key='root/1', match='structural-path', clickable=True)]
        self.assertFalse(inspect_ui(obs['phone'])['anchors'])

    def test_duplicate_noninteractive_text_counts(self):
        labels = [dict(node(), key='root/' + str(i), match='structural-path') for i in range(2)]
        obs = trio(labels)
        rows = compare_checkpoint('内容', obs)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['kind'], 'text_count')
        self.assertEqual(rows[0]['status'], 'passed')
        obs['phone']['nodes'].pop()
        rows = compare_checkpoint('内容', obs)
        self.assertEqual(rows[0]['status'], 'failed')
        self.assertEqual(rows[0]['actual'], {'phone': 1, 'tablet': 2, '2in1': 2})

    def test_unlabeled_structural_controls_are_explicit_omissions(self):
        unknown = dict(node('root/0', ''), match='structural-path', clickable=True, type='Row')
        settings = dict(node('settings', 'Settings'), clickable=True)
        obs = trio([unknown, settings])
        inspected = inspect_ui(obs['phone'])
        self.assertEqual(len(inspected['coverage']['omitted_controls']), 1)
        self.assertFalse(inspected['ambiguous'])
        rows = compare_checkpoint('覆盖', obs)
        self.assertEqual(sum(c['kind'] == 'presence' for c in rows), 1)
        self.assertTrue(any(c['kind'] == 'coverage_omission' for c in rows))
        nav = navigation_candidates(obs)
        self.assertEqual([a['label'] for a in nav['actions']], ['Settings'])
        self.assertEqual(len(nav['skipped']), 3)

    def test_missing_evidence_is_error(self):
        for obs in ({}, trio([]), {'phone': trio()['phone']}):
            self.assertTrue(compare_checkpoint('空', obs))
            self.assertTrue(all(c['status'] == 'error' for c in compare_checkpoint('空', obs)))
        obs = trio()
        obs['phone']['foreground_verified'] = False
        obs['tablet'].pop('screenshot')
        self.assertTrue(all(c['status'] == 'error' for c in compare_checkpoint('空', obs)))

    def test_complete_text_state_and_evidence(self):
        obs = trio()
        obs['phone']['nodes'][0]['enabled'] = False
        rows = compare_checkpoint('状态', obs)
        self.assertEqual(next(c for c in rows if c['kind'] == 'state')['status'], 'failed')
        self.assertEqual(rows[0]['evidence']['phone']['screenshot'], 'phone/screen.png')

    def test_wrong_three_roles_cannot_pass(self):
        obs = trio()
        obs['desktop'] = obs.pop('2in1')
        self.assertTrue(all(c['status'] == 'error' for c in compare_checkpoint('角色', obs)))
        for ev in obs.values():
            ev['nodes'] = [dict(node('settings', 'Settings'), clickable=True)]
        self.assertFalse(navigation_candidates(obs)['actions'])

    def test_safe_navigation_and_source_hints(self):
        nodes = [dict(node(str(i), label), clickable=True, type='Button')
                 for i, label in enumerate(('Settings', 'Delete', 'Pay', 'Mystery', 'Search'))]
        result = navigation_candidates(trio(nodes), source_hints=['Delete', 'Mystery'])
        self.assertEqual({a['label'] for a in result['actions']}, {'Settings', 'Search'})
        self.assertEqual(len(result['skipped']), 3)
        self.assertFalse(result['coverage']['source_hints_used_for_execution'])

    def test_freeze_and_tamper_and_missing_paths(self):
        plan = {'schema': 1, 'bundle': 'org.example.calc', 'coverage': {},
                'checkpoints': [{'id': 'launch', 'label': '启动', 'path': []}]}
        frozen = freeze_plan(plan)
        self.assertEqual(frozen, freeze_plan(frozen))
        validate_plan(frozen)
        frozen['bundle'] = 'other'
        with self.assertRaises(ValueError):
            validate_plan(frozen)
        plan['checkpoints'][0].pop('path')
        with self.assertRaises(ValueError):
            freeze_plan(plan)


if __name__ == '__main__':
    unittest.main()
