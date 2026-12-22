import importlib.util
from pathlib import Path
import tempfile
import unittest

from haprepair.analysis import analyze, compare


class BrowserTests(unittest.TestCase):
    def test_real_rendering_finds_three_defects_and_does_not_accept_hidden_fix(self):
        self.assertIsNotNone(importlib.util.find_spec('haprepair.browser'), 'Browser collector is missing')
        from haprepair.browser import capture_web
        html = '''<!doctype html><meta charset="utf-8"><style>
          body {margin:0} #wide {width:600px;height:40px}
          #title {width:80px;white-space:nowrap;overflow:hidden}
          #save {position:absolute;left:20px;top:180px;width:120px;height:40px}
          #cover {position:absolute;left:20px;top:180px;width:120px;height:40px;z-index:5}
          @media (min-width:900px) { #wide {width:999px} }
        </style><div id="wide">Wide layout</div><p id="title">A long required title that is clipped</p>
        <button id="save">Save</button><div id="cover">Overlay</div>'''
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            page = root / 'index.html'
            page.write_text(html, encoding='utf-8')
            before = capture_web(page.as_uri(), root / 'before', 'fixture', 390, 844)
            wide = next(n for n in before['nodes'] if n['key'] == 'wide')
            self.assertEqual(wide.get('computed_style', {}).get('width'), '600px')
            self.assertTrue(any('600px' in r['declarations'] for r in wide.get('matched_rules', [])))
            self.assertFalse(any('999px' in r['declarations'] for r in wide.get('matched_rules', [])))
            kinds = {i['kind'] for i in analyze(before)['issues']}
            self.assertEqual(kinds, {'horizontal-overflow', 'text-clipping', 'occlusion'})
            page.write_text(html.replace('width:600px', 'width:100%').replace('width:80px;white-space:nowrap;overflow:hidden',
                            'width:auto;white-space:normal;overflow:visible').replace('z-index:5', 'z-index:5;display:none'), encoding='utf-8')
            after = capture_web(page.as_uri(), root / 'after', 'fixture', 390, 844,
                                checks=[{'action': 'assert_visible', 'selector': '#save'}])
            self.assertEqual(analyze(after)['issues'], [])
            self.assertEqual(len(compare(before, after)['resolved']), 3)
            self.assertTrue(after['checks'][0]['passed'])
            hidden = dict(after, nodes=[n for n in after['nodes'] if n['key'] != 'save'])
            self.assertIn('occlusion:save', compare(before, hidden)['unverifiable'])


if __name__ == '__main__':
    unittest.main()
