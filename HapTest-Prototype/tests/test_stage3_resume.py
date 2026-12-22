import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from haprepair.evidence import write_json
from haprepair.repair import digest
from scripts.stage3_resume import retained_trials, run_trial
from haprepair.pipeline import tree_hashes


class ResumeTests(unittest.TestCase):
    def test_resumed_scoring_rejects_lf_answer_against_crlf_source_without_applying(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frozen, output = root/'frozen', root/'output'
            (frozen/'pristine').mkdir(parents=True)
            source = frozen/'pristine'/'app.js'
            source.write_bytes(b'first();\r\nsecond();\r\n')
            write_json(frozen/'case/source-only.prompt.json', {'messages':[]})
            freeze = {'source_hashes':tree_hashes(frozen/'pristine'), 'generation':{'num_ctx':16384,'num_predict':2500}}
            response = {'answer':{'edits':[{'path':'app.js','old':'first();\nsecond();','new':'fixed();'}]},
                        'usage':{'prompt_tokens':1,'completion_tokens':1}, 'elapsed_seconds':0}
            def reply(prompt, target, **kwargs):
                write_json(target, response)
                return response
            browser = Mock()
            with patch('scripts.stage3_resume.request_model', side_effect=reply):
                trial = run_trial(browser, frozen, output, freeze, {'id':'case','split':'development','editable':['app.js'],'ranges':{}}, 'source-only')
            self.assertEqual(trial['outcome'], 'invalid-patch')
            browser.new_context.assert_not_called()
            self.assertEqual((output/'case/source-only/source/app.js').read_bytes(), source.read_bytes())
            self.assertTrue((output/'case/source-only/model-response.json').is_file())

    def test_preserves_finished_failure_and_accounts_for_cancelled_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frozen, previous = root/'frozen', root/'previous'
            frozen.mkdir(); previous.mkdir()
            prompt = {'messages':['unchanged']}
            trial = {'case':'case', 'mode':'source-only', 'outcome':'invalid-patch', 'relative_dir':'case/source-only'}
            for mode in ('source-only', 'source-and-diagnosis'):
                folder = previous/'case'/mode
                folder.mkdir(parents=True)
                write_json(folder/'model-request.json', {})
            folder = previous/trial['relative_dir']
            write_json(folder/'prompt.json', prompt)
            write_json(folder/'model-response.json', {'answer':'original'})
            write_json(folder/'trial.json', trial)
            write_json(frozen/'freeze.json', {'cases':[{'id':'case'}], 'modes':['source-only','source-and-diagnosis'],
                'prompts':{'case/source-only.prompt.json':digest((folder/'prompt.json').read_bytes())}})
            state = {'status':'stopped-by-user', 'freeze_sha256':digest((frozen/'freeze.json').read_bytes()),
                     'trials':[trial], 'stop':{'requests_started':2, 'responses_received':1}}
            write_json(previous/'experiment.json', state)
            kept, requests, replies = retained_trials(frozen, previous)
            self.assertEqual((kept, requests, replies), ([trial], 2, 1))
            state['trials'].append(trial)
            write_json(previous/'experiment.json', state)
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                retained_trials(frozen, previous)
            state['trials'] = [trial]
            write_json(previous/'experiment.json', state)
            write_json(folder/'prompt.json', {'messages':['modified']})
            with self.assertRaisesRegex(ValueError, 'prompt differs'):
                retained_trials(frozen, previous)


if __name__ == '__main__':
    unittest.main()
