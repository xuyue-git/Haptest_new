import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from haprepair.diagnosis import diagnose
from haprepair.pipeline import auto_repair
from haprepair.repair import build_prompt, digest
from haprepair.evidence import write_json


class FunctionalDiagnosisTests(unittest.TestCase):
    def test_failed_business_check_has_runtime_grounded_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fragment = 'function saveGoal(v) { return parseInt(v.replace(/[^0-9]/g, "")); }'
            (root/'app.js').write_text(fragment, encoding='utf-8')
            trace = {'path':'app.js', 'line':1, 'source_sha256':digest((root/'app.js').read_bytes()),
                     'source_fragment':fragment, 'function':'saveGoal', 'count':1,
                     'basis':'CDP precise function coverage; unique script-to-source mapping'}
            report = {'scenario':'negative-goal', 'targets':{'web':{
                'analysis':{'viewport':{'width':376,'height':743}, 'issues':[]},
                'checks':[{'id':'negative-goal', 'action':'assert_business', 'passed':False,
                           'requirement':'A negative value must preserve the valid goal',
                           'actual':{'input':'-2345','saved':2345}, 'runtime_trace':[trace]}]}}}
            card = diagnose(report, root)
            self.assertEqual(len(card['findings']), 1)
            finding = card['findings'][0]
            self.assertEqual(finding['kind'], 'functional-failure')
            self.assertEqual(finding['boundary']['actual']['saved'], 2345)
            self.assertEqual(finding['source_candidates'][0]['source_rule'], fragment)
            self.assertEqual(finding['source_candidates'][0]['causality'], 'hypothesis')
            changed = dict(trace, source_sha256='0'*64)
            report['targets']['web']['checks'][0]['runtime_trace'] = [changed]
            self.assertEqual(diagnose(report, root)['findings'][0]['source_candidates'], [])

    def test_common_requirements_are_identical_in_three_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'app.js').write_text('function saveGoal(v) { return v; }', encoding='utf-8')
            report = {'scenario':'negative-goal', 'requirements':['Reject negative goals; retain prior value'],
                      'targets':{'web':{'analysis':{'viewport':{'width':376,'height':743},'issues':[]}, 'checks':[]}}}
            for mode in ('source-only','source-and-evidence','source-and-diagnosis'):
                payload = json.loads(build_prompt(root,['app.js'],report,mode)['messages'][1]['content'])
                self.assertEqual(payload.get('requirements'), report['requirements'])

    def test_candidate_outside_supplied_excerpt_is_not_exposed(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            fragment='function outside() { return 1; }'
            (root/'app.js').write_text('function inside() { return 0; }\n'+fragment,encoding='utf-8')
            trace={'path':'app.js','line':2,'source_sha256':digest((root/'app.js').read_bytes()),
                   'source_fragment':fragment,'function':'outside','count':1,'basis':'runtime coverage'}
            report={'scenario':'check','targets':{'web':{'analysis':{'viewport':{'width':376,'height':743},'issues':[]},
                    'checks':[{'id':'check','action':'assert_business','requirement':'Preserve expected value',
                               'passed':False,'runtime_trace':[trace]}]}}}
            prompt=build_prompt(root,['app.js'],report,'source-and-diagnosis',source_ranges={'app.js':[[1,1]]})
            self.assertEqual(json.loads(prompt['messages'][1]['content'])['diagnosis']['findings'][0]['source_candidates'],[])

    def test_localized_mode_never_calls_model_as_raw_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'app'; source.mkdir()
            (source/'style.css').write_text('body { color: black; }', encoding='utf-8')
            config = {'source':'app','files':['style.css'],'scenario':'business','state_token':'fixed',
                      'targets':[{'id':'web','platform':'web','entry':'index.html',
                                  'checks':[{'action':'assert_text','selector':'#save','value':'Saved'}]}]}
            manifest = root/'manifest.json'; write_json(manifest,config)
            evidence = {'schema':1,'scenario':'business','state_token':'fixed','producer':'playwright-chromium',
                        'viewport':{'width':376,'height':743}, 'nodes':[],
                        'capabilities':['geometry','text','text-metrics','hit-test'],
                        'checks':[{'action':'assert_text','selector':'#save','value':'Saved','passed':False}],
                        'actions_sha256':'fixed'}
            with patch('haprepair.pipeline.collect',return_value=evidence), patch('haprepair.pipeline.request_model') as model:
                result = auto_repair(manifest,root/'run',attempts=1)
            model.assert_not_called()
            self.assertEqual(result['status'],'incomplete')
            self.assertEqual(result['stage'],'diagnosis')


if __name__ == '__main__':
    unittest.main()
