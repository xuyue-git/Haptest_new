import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class CoreTests(unittest.TestCase):
    def test_android_java_patch_preserves_stale_source_and_binary_guards(self):
        from haprepair.repair import make_patch, apply_patchset, source_path
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); file=root/'Bridge.java'; file.write_text('class Bridge { int value=0; }')
            patch=make_patch(root,[{'path':'Bridge.java','old':'value=0','new':'value=1'}],'test')
            file.write_text('class Bridge { int value=2; }')
            with self.assertRaises(ValueError): apply_patchset(root,patch)
            self.assertIn('value=2',file.read_text())
            (root/'Bridge.class').write_bytes(b'class bytecode')
            with self.assertRaises(ValueError): source_path(root,'Bridge.class')
            file.write_text('class Bridge { int value=0; }'); apply_patchset(root,patch)
            self.assertIn('value=1',file.read_text())
            self.assertIn('value=0',(root/'.haprepair-backups'/patch['id']/'Bridge.java').read_text())

    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('haprepair'), 'haprepair implementation is missing')

    def test_import_viewer_uses_stable_id_and_reports_unknown_capabilities(self):
        from haprepair.evidence import import_haptest
        from haprepair.analysis import analyze
        raw = {'success': True, 'data': {'windowSize': [390, 844], 'jsonHierarchy': {
            '_id': 'random-uuid', 'id': 'save', '_type': 'Button', 'text': 'Save',
            'clickable': True, 'rect': {'x': 350, 'y': 20, 'width': 80, 'height': 40}, 'children': []}}}
        evidence = import_haptest(raw, 'save-form')
        self.assertEqual(evidence['nodes'][0]['key'], 'save')
        report = analyze(evidence)
        self.assertEqual(report['issues'][0]['kind'], 'horizontal-overflow')
        self.assertIn('text-clipping', report['unsupported'])
        self.assertIn('occlusion', report['unsupported'])

    def test_import_real_upstream_dump_and_serialized_page(self):
        from haprepair.evidence import import_haptest
        fixture = ROOT.parent / 'HapTest-upstream/test/resource/layout_login.json'
        evidence = import_haptest(json.loads(fixture.read_text(encoding='utf-8')), 'login')
        self.assertGreater(len(evidence['nodes']), 10)
        self.assertEqual(evidence['viewport']['width'], 1344)
        page = {'snapshot': {'screenWidth': 400, 'screenHeight': 800}, 'viewTree': {'root': {
            'type': 'Button', 'id': 'ok', 'bounds': [{'x': 10, 'y': 20}, {'x': 90, 'y': 60}], 'children': []}}}
        self.assertEqual(import_haptest(page, 'ok')['nodes'][0]['rect']['width'], 80)
        with self.assertRaises(ValueError):
            import_haptest({'success': False, 'data': None}, 'bad')
        with self.assertRaises(ValueError):
            import_haptest({'unexpected': 1}, 'bad')

    def test_geometry_does_not_invent_text_clipping_or_occlusion(self):
        from haprepair.analysis import analyze, compare
        base = {'schema': 1, 'scenario': 's', 'producer': 'test', 'viewport': {'width': 400, 'height': 800},
                'capabilities': ['geometry'], 'nodes': [
                    {'key': 'a', 'rect': {'x': 0, 'y': 0, 'width': 100, 'height': 30}, 'text': 'Long'*100},
                    {'key': 'b', 'rect': {'x': 0, 'y': 0, 'width': 100, 'height': 30}, 'text': 'B'}]}
        self.assertEqual(analyze(base)['issues'], [])
        with self.assertRaises(ValueError):
            compare(base, dict(base, scenario='different'))
        self.assertEqual(compare(base, base)['new'], [])

    def test_patch_is_reviewable_and_rejects_stale_source_and_path_escape(self):
        from haprepair.repair import make_patch, apply_patchset
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            file = root / 'style.css'
            file.write_text('.card {width: 500px;}\n', encoding='utf-8')
            patch = make_patch(root, [{'path': 'style.css', 'old': '500px', 'new': '100%'}], 'test')
            self.assertIn('-' + '.card', patch['diff'])
            file.write_text('changed', encoding='utf-8')
            with self.assertRaises(ValueError):
                apply_patchset(root, patch)
            self.assertEqual(file.read_text(), 'changed')
            for path in ('../escape.css', str(root.parent / 'escape.css')):
                with self.assertRaises(ValueError):
                    make_patch(root, [{'path': path, 'old': 'x', 'new': 'y'}], 'test')
            file.write_text('.card {width: 500px;}\n', encoding='utf-8')
            apply_patchset(root, patch)
            self.assertEqual(file.read_text(), '.card {width: 100%;}\n')
            self.assertEqual((root / '.haprepair-backups' / patch['id'] / 'style.css').read_text(), '.card {width: 500px;}\n')

    def test_patch_validates_all_files_before_any_write(self):
        from haprepair.repair import make_patch, apply_patchset
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('a.css', 'b.css'):
                (root / name).write_text('width: 500px', encoding='utf-8')
            patch = make_patch(root, [{'path': n, 'old': '500px', 'new': '100%'} for n in ('a.css', 'b.css')], 'test')
            (root / 'b.css').write_text('user edit', encoding='utf-8')
            with self.assertRaises(ValueError):
                apply_patchset(root, patch)
            self.assertEqual((root / 'a.css').read_text(), 'width: 500px')

    def test_moving_blocked_button_offscreen_is_not_a_verified_fix(self):
        from haprepair.analysis import compare
        base = {'schema': 1, 'scenario': 's', 'producer': 'test', 'viewport': {'width': 400, 'height': 800},
                'capabilities': ['geometry', 'hit-test', 'text-metrics'], 'nodes': [
                    {'key': 'save', 'match': 'id', 'text': 'Save', 'rect': {'x': 10, 'y': 20, 'width': 80, 'height': 40},
                     'occluded': True, 'occlusion_observed': True}]}
        after = dict(base, nodes=[dict(base['nodes'][0], rect={'x': 10, 'y': 1000, 'width': 80, 'height': 40},
                                      occluded=False, occlusion_observed=False)])
        result = compare(base, after)
        self.assertEqual(result['resolved'], [])
        self.assertIn('occlusion:save', result['unverifiable'])

    def test_nonfinite_geometry_is_rejected(self):
        from haprepair.analysis import analyze
        with self.assertRaises(ValueError):
            analyze({'schema': 1, 'scenario': 's', 'producer': 'test', 'viewport': {'width': float('nan'), 'height': 800},
                     'capabilities': ['geometry'], 'nodes': []})


if __name__ == '__main__':
    unittest.main()
