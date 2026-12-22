import json
from pathlib import Path
import tempfile
import unittest

from haprepair.repair import build_prompt, make_patch, digest


class SourceRangeTests(unittest.TestCase):
    def test_crlf_excerpt_is_byte_exact_and_can_generate_patch(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = b'<style>\r\n.card {\r\n width: 500px;\r\n}\r\n</style>\r\n'
            (root/'index.html').write_bytes(raw)
            ranges = {'index.html':[[1,5]]}
            prompt = build_prompt(root,['index.html'],{},'source-only',source_ranges=ranges)
            excerpt = json.loads(prompt['messages'][1]['content'])['files']['index.html']
            self.assertIn(raw.decode(),excerpt)
            old = '.card {\r\n width: 500px;\r\n}'
            patch = make_patch(root,[{'path':'index.html','old':old,'new':old.replace('500px','100%')}],
                               'fixture',source_ranges=ranges)
            self.assertEqual(patch['files'][0]['content'].encode(),raw.replace(b'500px',b'100%'))

    def test_large_file_prompt_uses_exact_declared_lines_and_full_file_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            text = '<style>\n.card {width: 500px;}\n</style>\n<script>' + 'x'*160000 + '</script>\n'
            (root/'index.html').write_text(text, encoding='utf-8')
            ranges = {'index.html': [[1, 3]]}
            prompt = build_prompt(root, ['index.html'], {'issues':[]}, 'source-only', source_ranges=ranges)
            payload = json.loads(prompt['messages'][1]['content'])
            self.assertEqual(payload['source_ranges'], ranges)
            self.assertIn('.card {width: 500px;}', payload['files']['index.html'])
            self.assertNotIn('x'*100, payload['files']['index.html'])
            self.assertEqual(prompt['source_hashes']['index.html'], digest((root/'index.html').read_bytes()))
            self.assertEqual(prompt['source_ranges'], ranges)

    def test_out_of_range_edit_is_rejected_even_when_fragment_is_unique(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'index.html').write_text('allowed\nprivate-code\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'declared source ranges'):
                make_patch(root, [{'path':'index.html','old':'private-code','new':'modified'}], 'fixture',
                           source_ranges={'index.html':[[1,1]]})

    def test_multiple_edits_keep_declared_boundary_after_length_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'index.html').write_text('before\nwidth:500px;\nheight:40px;\nafter\n', encoding='utf-8', newline='\n')
            patch = make_patch(root, [{'path':'index.html','old':'500px','new':'100%'},
                                      {'path':'index.html','old':'40px','new':'auto'}], 'fixture',
                               source_ranges={'index.html':[[2,3]]})
            self.assertEqual(patch['files'][0]['content'], 'before\nwidth:100%;\nheight:auto;\nafter\n')
            with self.assertRaisesRegex(ValueError, 'declared source ranges'):
                make_patch(root, [{'path':'index.html','old':'500px','new':'100%'},
                                  {'path':'index.html','old':'after','new':'hidden'}], 'fixture',
                           source_ranges={'index.html':[[2,3]]})

    def test_invalid_or_overlapping_ranges_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'index.html').write_text('a\nb\nc\n', encoding='utf-8')
            for ranges in ([[0,1]], [[2,1]], [[1,4]], [[1,2],[2,3]], [[True,2]], []):
                with self.subTest(ranges=ranges), self.assertRaises(ValueError):
                    build_prompt(root, ['index.html'], {}, 'source-only', source_ranges={'index.html':ranges})
