import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from stage4_protocol import conditions, case_passed


class Stage4ProtocolTests(unittest.TestCase):
    def test_failure_record_keeps_received_abstention_and_timeout_distinct(self):
        from stage4_experiment import trial_failure
        from haprepair.repair import ModelResponseError
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);response=root/'model-response.json'
            received=trial_failure(ValueError('Model abstained; no candidate'),'invalid-patch',root)
            self.assertFalse(received['response_received'])
            response.write_text('{"message":{"content":"{\\"edits\\":[]}"}}')
            received=trial_failure(ValueError('Model abstained; no candidate'),'invalid-patch',root)
            self.assertTrue(received['response_received'])
            self.assertEqual(received['outcome'],'invalid-patch')
            response.unlink()
            timeout=trial_failure(TimeoutError('timed out'),'model-error',root)
            self.assertFalse(timeout['response_received'])
            self.assertNotEqual(timeout['failure_kind'],received['failure_kind'])

    def test_candidate_integrity_allows_patch_backup_but_rejects_extra_file(self):
        from stage4_experiment import candidate_integrity
        from haprepair.pipeline import copy_source
        from haprepair.repair import make_patch,apply_patchset
        with tempfile.TemporaryDirectory() as folder:
            pristine=Path(folder)/'pristine';pristine.mkdir();(pristine/'view.js').write_text('const checked=false;')
            candidate=Path(folder)/'candidate';copy_source(pristine,candidate)
            patch=make_patch(candidate,[{'path':'view.js','old':'false','new':'true'}],'integrity check')
            apply_patchset(candidate,patch)
            self.assertTrue(candidate_integrity(candidate,pristine,patch))
            (candidate/'unexpected.js').write_text('tampered')
            self.assertFalse(candidate_integrity(candidate,pristine,patch))

    def test_resume_rejects_duplicate_positions_or_unfinished_generation(self):
        from stage4_experiment import validate_previous
        packet={'model':{'model':'pinned'},'cases':[{'id':'todo-bulk-keyboard'}],'modes':['source-only'],'expected_trials':12}
        trial={'case':'todo-bulk-keyboard','mode':'source-only','response_received':True}
        state={'model':packet['model'],'expected_trials':12,'generation_requests':1,'responses_received':1,'trials':[trial]}
        validate_previous(state,packet)
        duplicate=copy.deepcopy(state);duplicate['trials'].append(trial);duplicate['generation_requests']=2;duplicate['responses_received']=2
        with self.assertRaises(ValueError):validate_previous(duplicate,packet)
        pending=copy.deepcopy(state);pending['generation_requests']=2
        with self.assertRaises(ValueError):validate_previous(pending,packet)

    def test_runtime_rejects_shared_service_cpu_fallback_and_memory_pressure(self):
        from stage4_experiment import require_runtime
        state={'api_url':'http://127.0.0.1:11435/api/chat','free_gib':1.5,'models':[{
            'name':'qwen3.5:4b','context_length':16384,'size_vram':1800000000,
            'digest':'2a654d98e6fba55d452b7043684e9b57a947e393bbffa62485a7aac05ee4eefd'}]}
        require_runtime(state)
        shared=copy.deepcopy(state);shared['api_url']='http://127.0.0.1:11434/api/chat'
        with self.assertRaises(ValueError):require_runtime(shared)
        cpu=copy.deepcopy(state);cpu['models'][0]['size_vram']=0
        with self.assertRaises(ValueError):require_runtime(cpu)
        pressure=copy.deepcopy(state);pressure['free_gib']=0.9
        with self.assertRaises(ValueError):require_runtime(pressure)

    def test_same_source_requirements_system_and_output_contract_without_trace_leak(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'main.js').write_text('function save() { return 7; }')
            report={'scenario':'todo-bulk-keyboard','requirements':'Space must toggle tasks',
                    'targets':{'main':{'checks':[{'id':'bulk','action':'assert_business','passed':False,
                        'requirement':'Space must toggle tasks','actual':{'checked':False},'expected':True,
                        'runtime_trace':[{'path':'main.js','line':1,'source_sha256':
                            __import__('hashlib').sha256((root/'main.js').read_bytes()).hexdigest(),
                            'source_fragment':'function save() { return 7; }','function':'save','count':1,'basis':'actual execution'}]}],
                        'analysis':{'viewport':{'width':376,'height':743},'issues':[]}}}}
            original=copy.deepcopy(report)
            prompts=conditions(root,['main.js'],report)
            self.assertEqual(report,original)
            self.assertEqual(len(prompts),3)
            payloads=[json.loads(p['messages'][1]['content']) for p in prompts.values()]
            self.assertTrue(all(x['files']==payloads[0]['files'] and x['requirements']==payloads[0]['requirements'] for x in payloads))
            self.assertEqual(len({p['messages'][0]['content'] for p in prompts.values()}),1)
            self.assertEqual({p['mode'] for p in prompts.values()},{'source-only'})
            raw=payloads[1]['runtime_evidence']
            self.assertNotIn('runtime_trace',json.dumps(raw))
            self.assertNotIn('source_sha256',json.dumps(raw))
            self.assertTrue(payloads[2]['diagnosis']['findings'][0]['source_candidates'])
            self.assertEqual(len({json.dumps(p['messages']) for p in prompts.values()}),3)

    def test_oracle_rejects_primary_fix_that_breaks_a_control(self):
        self.assertTrue(case_passed('todo-bulk-keyboard',{'keyboard_completed':True,'keyboard_reverted':True,'pointer_control':True,'individual_control':True}))
        self.assertFalse(case_passed('todo-bulk-keyboard',{'keyboard_completed':True,'keyboard_reverted':True,'pointer_control':False,'individual_control':True}))
        self.assertFalse(case_passed('expense-responsive',{'outer_width':377,'viewport_width':376,'controls_ok':True}))
        self.assertTrue(case_passed('expense-responsive',{'outer_width':376,'viewport_width':376,'controls_ok':True,'cardsFit':True,'documentUnclipped':True}))
        self.assertFalse(case_passed('expense-responsive',{'outer_width':376,'viewport_width':376,'controls_ok':True,'cardsFit':True,'documentUnclipped':False}))
        self.assertFalse(case_passed('todo-clear-toggle',{'empty':True,'master_unchecked':False,'main_hidden':True,'controls_ok':True}))
        self.assertFalse(case_passed('expense-date',{'selected_date':'2026-01-15','displayed_date':'14 Jan 2026','expected_date':'15 Jan 2026','stored_date':'2026-01-15','controls_ok':True}))
        self.assertFalse(case_passed('expense-date',{'controls_ok':True}))
        self.assertTrue(case_passed('expense-date',{'selected_date':'2026-01-15','displayed_date':'15 Jan 2026','expected_date':'15 Jan 2026','stored_date':'2026-01-15','leap_date_correct':True,'controls_ok':True}))


if __name__=='__main__':unittest.main()
