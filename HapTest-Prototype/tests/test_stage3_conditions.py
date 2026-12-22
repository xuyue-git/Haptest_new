import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from haprepair.evidence import write_json
from haprepair.repair import digest
from scripts.stage3_experiment import conditions, implementation_hashes, run, validate_baseline


class Stage3ConditionTests(unittest.TestCase):
    def test_queue_baseline_requires_independent_valid_upper_boundary(self):
        proof={'checks':[{'passed':False,'actual':{'invalid_server_absent':True}},
                         {'id':'food-upper-bound','passed':False,'actual':{}}], 'page_errors':[]}
        with self.assertRaisesRegex(ValueError,'healthy'):
            validate_baseline('invalid-food-queue',proof)
        proof['checks'][1]['passed']=True
        validate_baseline('invalid-food-queue',proof)

    def test_delayed_profile_baseline_requires_genuine_eventual_success(self):
        proof={'checks':[{'passed':False,'actual':{'before':{'waiting':False,'save_disabled':False,'modal':'No callback'},
                                                  'server_saved':True,'eventual_success':False}}], 'page_errors':[]}
        with self.assertRaisesRegex(ValueError,'healthy'):
            validate_baseline('profile-delayed-response',proof)
    def test_runtime_localization_is_not_leaked_into_raw_input(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            fragment='function submit(v) { return v; }'
            (root/'app.js').write_text(fragment,encoding='utf-8')
            trace={'path':'app.js','line':1,'source_sha256':digest((root/'app.js').read_bytes()),
                   'source_fragment':fragment,'function':'submit','count':1,'basis':'runtime coverage'}
            report={'scenario':'check','requirements':['Preserve the server value'],
                    'targets':{'web':{'analysis':{'viewport':{'width':376,'height':743},'issues':[]},
                    'checks':[{'id':'check','action':'assert_business','requirement':'Preserve the server value',
                               'passed':False,'actual':{'saved':0},'runtime_trace':[trace]}]}}}
            report['healthy_controls']=[{'checks':[{'runtime_trace':[trace]}]}]
            prompts=conditions(root,{'files':['app.js'],'ranges':{},'editable':['app.js']},report)
            payloads={mode:json.loads(prompt['messages'][1]['content']) for mode,prompt in prompts.items()}
            self.assertNotIn('runtime_trace',payloads['source-and-evidence']['runtime_evidence']['targets']['web']['checks'][0])
            self.assertNotIn('runtime_trace',payloads['source-and-evidence']['runtime_evidence']['healthy_controls'][0]['checks'][0])
            self.assertEqual(payloads['source-and-diagnosis']['diagnosis']['findings'][0]['source_candidates'][0]['line'],1)
            self.assertEqual(len({payload['files']['app.js'] for payload in payloads.values()}),1)
            self.assertNotIn('runtime_evidence',payloads['source-only'])

    def test_missing_grounding_stops_condition_preparation(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'app.js').write_text('function submit(v) { return v; }',encoding='utf-8')
            report={'scenario':'check','requirements':['Preserve server state'],
                    'targets':{'web':{'analysis':{'viewport':{'width':376,'height':743},'issues':[]},'checks':[]}}}
            with self.assertRaisesRegex(ValueError,'no fallback'):
                conditions(root,{'files':['app.js'],'ranges':{},'editable':['app.js']},report)

    def test_changed_frozen_prompt_is_rejected_before_any_model_request(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);pristine=root/'pristine';pristine.mkdir()
            (pristine/'app.js').write_text('original',encoding='utf-8')
            (root/'prompt.json').write_text('modified',encoding='utf-8')
            identity={'model':'fixed'}
            freeze={'status':'ready-browser-only','implementation_sha256':implementation_hashes(),
                    'source_hashes':{'app.js':digest((pristine/'app.js').read_bytes())},
                    'model':identity,'prompts':{'prompt.json':digest(b'original')}}
            write_json(root/'freeze.json',freeze)
            with patch('scripts.stage3_experiment.model_identity',return_value=identity),patch('scripts.stage3_experiment.request_model') as model:
                with self.assertRaisesRegex(ValueError,'Frozen prompt changed'):
                    run(root,root/'experiment')
                model.assert_not_called()
                self.assertFalse((root/'experiment').exists())


if __name__=='__main__':
    unittest.main()
