import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from haprepair.pipeline import auto_repair, prepare, verify, regression_status, copy_source, deploy
from haprepair.repair import digest, make_patch
from haprepair.evidence import read_json, write_json


def sample_evidence():
    return {'schema': 1, 'scenario': 'meal', 'state_token': 'fixture', 'producer': 'playwright-chromium',
            'viewport': {'width': 390, 'height': 844}, 'capabilities': ['geometry','text','hit-test','text-metrics'],
            'actions_sha256': 'same', 'checks': [{'action': 'assert_text', 'passed': True}],
            'nodes': [{'key': 'save', 'match': 'id', 'text': 'Save', 'visible': True,
                       'rect': {'x': 5,'y': 5,'width': 30,'height': 30}, 'occlusion_observed': True}]}


class PipelineTests(unittest.TestCase):
    def test_owned_service_is_stopped_before_replacing_its_open_artifact(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            artifact=root/'backend.jar';artifact.write_bytes(b'old')
            target={'pre_build':[{'argv':[sys.executable,'-c','from pathlib import Path; Path("stopped").touch()']}],
                    'build':{'argv':[sys.executable,'-c','from pathlib import Path; Path("backend.jar").write_bytes(b"new")'],
                             'artifact':'backend.jar'}}
            original=Path.unlink
            def locked(path,*args,**kwargs):
                if path == artifact and not (root/'stopped').exists():raise PermissionError('Artifact is open by owned service')
                return original(path,*args,**kwargs)
            with patch.object(Path,'unlink',locked):deploy(target,root,root/'logs')
            self.assertEqual(artifact.read_bytes(),b'new')

    def test_device_condition_cannot_pass_without_expected_actual_viewport(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            _, manifest=self.setup_run(root)
            config=read_json(manifest)
            config['targets'][0]['expected_viewport']={'width':301,'height':743}
            write_json(manifest,config)
            with patch('haprepair.pipeline.collect',return_value=sample_evidence()),patch('haprepair.pipeline.request_model') as model:
                result=auto_repair(manifest,root/'run',attempts=1)
            self.assertEqual(result['status'],'failed')
            self.assertEqual(result['stage'],'baseline')
            model.assert_not_called()

    def test_verify_rechecks_declared_ranges_and_rejects_forged_content(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, manifest = self.setup_run(root)
            (source/'style.css').write_bytes(b'body{width:500px}\n.private{color:red}\n')
            config = read_json(manifest)
            config['source_ranges'] = {'style.css':[[1,1]]}
            write_json(manifest,config)
            with patch('haprepair.pipeline.collect',return_value=sample_evidence()):
                prepare(manifest,root/'baseline')
                candidate = make_patch(source,[{'path':'style.css','old':'500px','new':'100%'}],
                                       'fixture',source_ranges=config['source_ranges'])
                write_json(root/'patch.json',candidate)
                self.assertEqual(verify(root/'baseline',root/'patch.json',None,root/'valid')['status'],'passed')
                candidate['files'][0]['content'] = candidate['files'][0]['content'].replace('red','blue')
                candidate['files'][0]['after_sha256'] = digest(candidate['files'][0]['content'].encode())
                write_json(root/'forged.json',candidate)
                with self.assertRaisesRegex(ValueError,'range-checked edits'):
                    verify(root/'baseline',root/'forged.json',None,root/'forged-run')
                self.assertFalse((root/'forged-run').exists())

    def test_source_copy_excludes_maven_generated_target(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'source'
            (source/'target').mkdir(parents=True)
            (source/'target/old.jar').write_bytes(b'generated')
            (source/'pom.xml').write_text('<project/>', encoding='utf-8')
            copy_source(source, root/'copy')
            self.assertTrue((root/'copy/pom.xml').is_file())
            self.assertFalse((root/'copy/target').exists())

    def setup_run(self, root):
        source = root/'app'
        source.mkdir()
        (source/'style.css').write_text('body{width:500px}', encoding='utf-8')
        config = {'source': 'app', 'files': ['style.css'], 'scenario': 'meal', 'state_token': 'fixture',
                  'targets': [{'id': 'web', 'platform': 'web', 'entry': 'index.html', 'checks': [{'action': 'assert_text', 'selector': '#save', 'value': 'Save'}]}]}
        write_json(root/'config.json', config)
        return source, root/'config.json'

    def test_auto_detection_does_not_build_model_input_for_large_unverified_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            (source/'style.css').write_text('/*' + 'a'*160000 + '*/', encoding='utf-8')
            evidence = sample_evidence()
            evidence['unverified_checks'] = ['native-overlay-occlusion', 'native-webview-orientation']
            with patch('haprepair.pipeline.collect', return_value=evidence), patch('haprepair.pipeline.request_model') as model:
                result = auto_repair(config, root/'auto', attempts=1)
            self.assertEqual(result['status'], 'incomplete')
            self.assertEqual(result['baseline_status'], 'baseline-collected')
            self.assertEqual(result['attempts'], [])
            self.assertFalse((root/'auto/baseline/prompt.json').exists())
            model.assert_not_called()

    def test_auto_detected_issue_retains_model_source_size_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            (source/'style.css').write_text('/*' + 'a'*160000 + '*/', encoding='utf-8')
            evidence = sample_evidence()
            evidence['nodes'][0]['rect']['x'] = 380
            with patch('haprepair.pipeline.collect', return_value=evidence), patch('haprepair.pipeline.request_model') as model:
                result = auto_repair(config, root/'auto', attempts=1)
            self.assertEqual(result['status'], 'failed')
            self.assertEqual(result['stage'], 'prompt')
            self.assertIn('150 KB', result['error'])
            model.assert_not_called()

    def test_regression_without_checks_or_with_changed_actions_never_passes(self):
        a = sample_evidence()
        b = copy.deepcopy(a)
        b['checks'] = []
        self.assertEqual(regression_status(a, b)['status'], 'incomplete')
        b['checks'] = a['checks']
        b['actions_sha256'] = 'changed'
        self.assertEqual(regression_status(a, b)['status'], 'incomplete')

    def test_review_digest_before_any_apply_and_isolated_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            with patch('haprepair.pipeline.collect', return_value=sample_evidence()):
                prepare(config, root/'baseline')
                candidate = make_patch(source, [{'path':'style.css','old':'500px','new':'100%'}], 'test-fixture')
                write_json(root/'patch.json', candidate)
                with self.assertRaises(ValueError):
                    verify(root/'baseline', root/'patch.json', 'bad-digest', root/'retest')
                self.assertFalse((root/'retest').exists())
                result = verify(root/'baseline', root/'patch.json', digest((root/'patch.json').read_bytes()), root/'retest')
            self.assertEqual(result['status'], 'passed')
            self.assertEqual((source/'style.css').read_text(), 'body{width:500px}')
            self.assertEqual((root/'retest/work/style.css').read_text(), 'body{width:100%}')

    def test_failed_build_stops_install_and_retains_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, config = self.setup_run(root)
            value = json.loads(config.read_text())
            value['targets'][0].update(build={'argv':[sys.executable,'-c','raise SystemExit(7)'], 'artifact':'app.apk'},
                                       install={'argv':[sys.executable,'-c','from pathlib import Path; Path("installed").touch()']})
            write_json(config, value)
            result = prepare(config, root/'baseline')
            self.assertEqual(result['status'], 'failed')
            self.assertFalse((root/'baseline/work/installed').exists())
            self.assertTrue((root/'baseline/report.html').exists())

    def test_zero_exit_without_fresh_artifact_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            (source/'app.apk').write_bytes(b'old')
            value = json.loads(config.read_text())
            value['targets'][0]['build'] = {'argv':[sys.executable,'-c','pass'], 'artifact':'app.apk'}
            write_json(config, value)
            result = prepare(config, root/'baseline')
            self.assertEqual(result['status'], 'failed')
            self.assertIn('fresh', result['error'])

    def test_empty_targets_rejected_before_running(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, config = self.setup_run(root)
            value = json.loads(config.read_text())
            value['targets'] = []
            write_json(config, value)
            with self.assertRaises(ValueError):
                prepare(config, root/'baseline')

    def test_changed_assertions_and_missing_state_cannot_pass(self):
        a = sample_evidence()
        b = copy.deepcopy(a)
        b['checks'] = [{'action':'assert_visible','passed':True}]
        self.assertEqual(regression_status(a,b)['status'], 'incomplete')
        a.pop('state_token')
        b = copy.deepcopy(a)
        self.assertEqual(regression_status(a,b)['status'], 'incomplete')

    def test_non_allowlisted_baseline_file_changes_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            (source/'build.py').write_text('print("original")')
            with patch('haprepair.pipeline.collect', return_value=sample_evidence()):
                prepare(config, root/'baseline')
            candidate = make_patch(source, [{'path':'style.css','old':'500px','new':'100%'}], 'fixture')
            write_json(root/'patch.json', candidate)
            (root/'baseline/pristine/build.py').write_text('print("changed")')
            with self.assertRaises(ValueError):
                verify(root/'baseline', root/'patch.json', digest((root/'patch.json').read_bytes()), root/'retest')
            self.assertFalse((root/'retest').exists())

    def test_zero_exit_setup_failure_stops_capture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, config = self.setup_run(root)
            value = json.loads(config.read_text())
            value['targets'][0]['setup'] = [{'argv':[sys.executable,'-c','print("Error: ability start failed")']}]
            write_json(config,value)
            with patch('haprepair.pipeline.collect', return_value=sample_evidence()) as capture:
                result = prepare(config,root/'baseline')
            self.assertEqual(result['status'],'failed')
            capture.assert_not_called()

    def test_cli_regression_rejects_missing_metadata(self):
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            ev=sample_evidence()
            ev.pop('state_token')
            ev.pop('actions_sha256')
            write_json(root/'before.json',ev)
            write_json(root/'after.json',ev)
            proc=subprocess.run([sys.executable,'-m','haprepair','compare',str(root/'before.json'),str(root/'after.json'),
                                 '--out',str(root/'result.json'),'--regression'],capture_output=True)
            self.assertEqual(proc.returncode,1)

    def test_build_and_install_use_fresh_artifact_in_work_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            value = json.loads(config.read_text())
            value['targets'][0].update(
                build={'argv':[sys.executable,'-c','from pathlib import Path; Path("app.bin").write_bytes(b"new artifact")'],'artifact':'app.bin'},
                install={'argv':[sys.executable,'-c','import sys; from pathlib import Path; Path("installed.bin").write_bytes(Path(sys.argv[1]).read_bytes())','{artifact}']})
            write_json(config,value)
            with patch('haprepair.pipeline.collect', return_value=sample_evidence()):
                result=prepare(config,root/'baseline')
            self.assertEqual(result['status'],'baseline-collected')
            self.assertEqual((root/'baseline/work/installed.bin').read_bytes(),b'new artifact')
            self.assertFalse((source/'app.bin').exists())

    def test_auto_repair_calls_model_retests_and_writes_back_only_after_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            configured=read_json(config)
            configured['model_timeout_seconds']=600
            write_json(config,configured)
            (source/'build').mkdir()
            (source/'build/cache.bin').write_bytes(b'generated artifact')
            def collect_from_source(target, work, output, manifest):
                evidence = sample_evidence()
                if '500px' in (work/'style.css').read_text(encoding='utf-8'):
                    evidence['nodes'][0]['rect']['x'] = 380
                return evidence
            response = {'model':'fixture-model', 'answer':{'edits':[
                {'path':'style.css', 'old':'body{width:500px}', 'new':'body{width:100%}'}]}}
            with patch('haprepair.pipeline.collect', side_effect=collect_from_source), \
                 patch('haprepair.pipeline.request_model', return_value=response) as model:
                result = auto_repair(config, root/'automatic', mode='source-and-evidence',
                                     attempts=1, write_back=True)
            self.assertEqual(result['status'], 'repaired')
            model.assert_called_once()
            self.assertEqual(model.call_args.kwargs['timeout_seconds'],600)
            self.assertEqual(result['model_timeout_seconds'],600)
            self.assertEqual((source/'style.css').read_text(), 'body{width:100%}')
            self.assertEqual(read_json(root/'automatic/attempt-01/regression/review.json')['mode'], 'autonomous-candidate')
            self.assertTrue((source/'.haprepair-backups').is_dir())

    def test_auto_repair_rejects_invalid_model_edit_without_changing_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            def broken_evidence(*args):
                evidence = sample_evidence()
                evidence['nodes'][0]['rect']['x'] = 380
                return evidence
            response = {'model':'fixture-model', 'answer':{'edits':[
                {'path':'style.css', 'old':'missing rule', 'new':'body{width:100%}'}]}}
            with patch('haprepair.pipeline.collect', side_effect=broken_evidence), \
                 patch('haprepair.pipeline.request_model', return_value=response):
                result = auto_repair(config, root/'automatic', mode='source-and-evidence',
                                     attempts=1, write_back=True)
            self.assertEqual(result['status'], 'unrepaired')
            self.assertEqual((source/'style.css').read_text(), 'body{width:500px}')
            self.assertEqual(read_json(root/'automatic/run.json')['attempts'][0]['status'], 'error')

    def test_auto_repair_rejects_new_source_file_before_write_back(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            def collect_from_source(target, work, output, manifest):
                evidence = sample_evidence()
                if '500px' in (work/'style.css').read_text(encoding='utf-8'):
                    evidence['nodes'][0]['rect']['x'] = 380
                return evidence
            def model_response(*args, **kwargs):
                (source/'new.css').write_text('body{color:red}', encoding='utf-8')
                return {'model': 'fixture-model', 'answer': {'edits': [
                    {'path': 'style.css', 'old': 'body{width:500px}', 'new': 'body{width:100%}'}]}}
            with patch('haprepair.pipeline.collect', side_effect=collect_from_source), \
                 patch('haprepair.pipeline.request_model', side_effect=model_response):
                result = auto_repair(config, root/'automatic', mode='source-and-evidence',
                                     attempts=1, write_back=True)
            self.assertEqual(result['status'], 'failed')
            self.assertEqual(result['stage'], 'write-back')
            self.assertEqual((source/'style.css').read_text(), 'body{width:500px}')
            self.assertEqual((source/'new.css').read_text(), 'body{color:red}')

    def test_pipeline_read_only_context_cannot_be_edited(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, config = self.setup_run(root)
            (source/'index.html').write_text('<h1>Original</h1>', encoding='utf-8')
            manifest = read_json(config)
            manifest.update(files=['style.css', 'index.html'], editable_files=['style.css'])
            write_json(config, manifest)
            with patch('haprepair.pipeline.collect', return_value=sample_evidence()):
                prepare(config, root/'baseline')
            candidate = make_patch(source, [{'path':'index.html', 'old':'Original', 'new':'Changed'}], 'fixture')
            write_json(root/'patch.json', candidate)
            with self.assertRaisesRegex(ValueError, 'allowlist'):
                verify(root/'baseline', root/'patch.json', digest((root/'patch.json').read_bytes()), root/'retest')
            self.assertEqual((source/'index.html').read_text(), '<h1>Original</h1>')

    def test_auto_repair_does_not_treat_unobservable_native_issue_as_clean(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, config = self.setup_run(root)
            evidence = sample_evidence()
            evidence['capabilities'] = ['geometry', 'text']
            evidence['producer'] = 'haptest-viewer'
            with patch('haprepair.pipeline.collect', return_value=evidence), \
                 patch('haprepair.pipeline.request_model') as model:
                result = auto_repair(config, root/'automatic', attempts=1)
            self.assertEqual(result['status'], 'incomplete')
            model.assert_not_called()
