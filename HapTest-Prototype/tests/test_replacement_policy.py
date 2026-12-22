import json
from pathlib import Path
import tempfile
import unittest

from haprepair.diagnosis import validate_inspection
from haprepair.repair import apply_patchset, build_prompt, digest, make_patch


class ReplacementPolicyTests(unittest.TestCase):
    def test_lf_reply_maps_to_crlf_source_and_preserves_raw_edits_and_hashes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = b'outside\r\nfirst();\r\nsecond();\r\nprivate();\r\n'
            path = root/'app.js'; path.write_bytes(raw)
            edits = [{'path':'app.js', 'old':'first();\nsecond();', 'new':'fixed();\nmore();'}]
            proposal = make_patch(root, edits, 'test', source_ranges={'app.js':[[2,3]]}, match_policy='crlf-lf')
            expected = raw.replace(b'first();\r\nsecond();', b'fixed();\r\nmore();')
            self.assertEqual(proposal['files'][0]['content'].encode(), expected)
            self.assertEqual(proposal['files'][0]['before_sha256'], digest(raw))
            self.assertEqual(proposal['files'][0]['after_sha256'], digest(expected))
            self.assertEqual(proposal['edits'], edits)
            self.assertEqual(proposal['replacement_match_policy'], 'crlf-lf')
            self.assertEqual(path.read_bytes(), raw)
            apply_patchset(root, proposal)
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual((root/'.haprepair-backups'/proposal['id']/'app.js').read_bytes(), raw)

    def test_policy_rejects_ambiguous_wrong_file_mixed_eol_and_outside_range(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); path = root/'app.js'
            old = 'first();\nsecond();'
            for raw in (b'first();\r\nsecond();\r\nfirst();\r\nsecond();', b'first();\rsecond();'):
                with self.subTest(raw=raw):
                    path.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        make_patch(root,[{'path':'app.js','old':old,'new':'fixed();'}],'test',match_policy='crlf-lf')
                    self.assertEqual(path.read_bytes(),raw)
            path.write_bytes(b'first();\r\nsecond();\nthird();')
            with self.assertRaisesRegex(ValueError,'mixed'):
                make_patch(root,[{'path':'app.js','old':'first();\nsecond();\nthird();','new':'fixed();\nmore();'}],
                           'test',match_policy='crlf-lf')
            with self.assertRaisesRegex(ValueError,'infer'):
                make_patch(root,[{'path':'app.js','old':'third();','new':'fixed();\nmore();'}],'test',match_policy='crlf-lf')
            path.write_bytes(b'outside\r\nfirst();\r\nsecond();\r\n')
            with self.assertRaisesRegex(ValueError,'declared source ranges'):
                make_patch(root,[{'path':'app.js','old':old,'new':'fixed();'}],'test',
                           source_ranges={'app.js':[[1,1]]},match_policy='crlf-lf')
            (root/'other.js').write_bytes(b'unrelated();\r\n')
            with self.assertRaisesRegex(ValueError,'exactly one'):
                make_patch(root,[{'path':'other.js','old':old,'new':'fixed();'}],'test',match_policy='crlf-lf')
            with self.assertRaisesRegex(ValueError,'exactly one'):
                make_patch(root,[{'path':'app.js','old':'first();\n second();','new':'fixed();'}],'test',match_policy='crlf-lf')

    def test_uniform_fragment_in_mixed_file_preserves_unedited_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);raw=b'outside\nfirst();\r\nsecond();\r\nprivate();\n'
            (root/'app.js').write_bytes(raw)
            edits=[{'path':'app.js','old':'first();\nsecond();','new':'fixed();\nmore();'}]
            proposal=make_patch(root,edits,'test',source_ranges={'app.js':[[2,3]]},match_policy='crlf-lf')
            self.assertEqual(proposal['files'][0]['content'].encode(),raw.replace(b'first();\r\nsecond();',b'fixed();\r\nmore();'))

    def test_crlf_answer_preserves_lf_source_and_multiple_range_offsets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); path=root/'app.js'
            path.write_bytes(b'outside\nfirst();\nsecond();\nthird();\nprivate();\n')
            edits=[{'path':'app.js','old':'first();\r\nsecond();','new':'longer();\r\nmore();\r\n'},
                   {'path':'app.js','old':'third();','new':'last();'}]
            proposal=make_patch(root,edits,'test',source_ranges={'app.js':[[2,4]]},match_policy='crlf-lf')
            self.assertEqual(proposal['files'][0]['content'],'outside\nlonger();\nmore();\n\nlast();\nprivate();\n')
            with self.assertRaisesRegex(ValueError,'declared source ranges'):
                make_patch(root,edits+[{'path':'app.js','old':'private();','new':'wrong();'}],'test',
                           source_ranges={'app.js':[[2,4]]},match_policy='crlf-lf')

    def test_citation_uses_same_explicit_policy_and_default_remains_exact(self):
        rule='function save() {\r\n old();\r\n}'
        card={'findings':[{'id':'f','kind':'functional-failure','observed_node':'save',
                          'source_candidates':[{'path':'app.js','line':1,'source_rule':rule}]}]}
        answer={'inspection':[{'id':'f','kind':'functional-failure','node':'save','path':'app.js','line':1,
                               'hypothesis':'test','alternative':'other','regression_check':'real run'}],
                'edits':[{'path':'app.js','old':rule.replace('\r\n','\n'),'new':'fixed();'}]}
        with self.assertRaisesRegex(ValueError,'cited source rule'):
            validate_inspection(answer,card)
        validate_inspection(answer,card,match_policy='crlf-lf')
        answer['edits'][0]['old']=answer['edits'][0]['old'].replace(' old();','  old();')
        with self.assertRaisesRegex(ValueError,'cited source rule'):
            validate_inspection(answer,card,match_policy='crlf-lf')
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'app.js').write_bytes(rule.encode())
            prompt=build_prompt(root,['app.js'],{},'source-only',match_policy='crlf-lf')
            self.assertEqual(prompt['replacement_match_policy'],'crlf-lf')
            self.assertIn('CRLF',prompt['messages'][0]['content'])
            self.assertIn(rule,json.loads(prompt['messages'][1]['content'])['files']['app.js'])
            with self.assertRaises(ValueError):
                build_prompt(root,['app.js'],{},'source-only',match_policy='ignore-whitespace')
