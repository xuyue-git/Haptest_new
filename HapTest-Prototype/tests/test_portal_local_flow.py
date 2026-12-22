"""Route dynamic repairs locally and preserve the frozen-plan retest contract."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from haprepair.portal_jobs import PortalJobs, PortalError, read, sha
from haprepair.pipeline import IGNORED_SOURCE_NAMES, tree_hashes


class LocalFixture:
    def __init__(self):
        self.calls = 0
        self.configured = True

    def public(self):
        return dict(provider='local', configured=self.configured, protocol='ollama',
                    endpoint='http://127.0.0.1:11435/api/chat', model='fixture', visionEnabled=False)

    def configure(self, payload):
        self.configured = bool(payload.get('model'))
        return self.public()

    def generate(self, handoff, directory):
        self.calls += 1
        directory.mkdir(parents=True, exist_ok=False)
        return dict(response={'rationale':'observed text difference',
                             'edits':[dict(path='pages/Main.ets', old='before', new='after')]},
                    invocation=dict(provider='local', model='fixture', status='completed'))

    def recover(self, handoff, directory):
        return read(directory/'result.json') if (directory/'result.json').is_file() else None


class LocalFlow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch('haprepair.portal_jobs.ROOT', self.root).start()
        self.cloud = MagicMock()
        self.local = LocalFixture()
        self.jobs = PortalJobs(self.root/'state', model=self.cloud, local_model=self.local)
        self.jobs.sources = self.root/'sources'; self.jobs.sources.mkdir()
        self.project = dict(id='p', name='unrelated Stage app', supported=True)
        self.jobs.data['projects'].append(self.project)
        self.run = self.jobs.new_run(self.project, testMode='three-device-consistency')
        source = self.root/'app'; (source/'pages').mkdir(parents=True)
        (source/'pages/Main.ets').write_text('before')
        directory = Path(self.run['output'])/'consistency'; directory.mkdir()
        self.report = directory/'report.json'
        self.report.write_text(json.dumps(dict(finished_at='done', verdict='failed', source=str(source),
            source_hashes=tree_hashes(source, IGNORED_SOURCE_NAMES), checks=[{'status':'failed'}])))
        self.run.update(phase='awaiting_review', isActive=False, reportSha256=sha(self.report))
        self.repair = MagicMock()
        def prepare(baseline, folder, candidate, include_images=False):
            folder.mkdir(); candidate.mkdir()
            (folder/'model-handoff.json').write_text(json.dumps(dict(candidate=str(candidate),
                messages=[{'role':'user','content':'repair actual difference'}],
                source_hashes={'pages/Main.ets':sha(source/'pages/Main.ets')},
                plan_path=str(folder/'plan.json'))))
            (folder/'plan.json').write_text('{"digest":"original-frozen-plan"}')
        self.repair.prepare.side_effect = prepare
        self.repair.apply.side_effect = lambda folder, response: (folder/'patch.json').write_text(json.dumps({'files':[]}))
        patch('haprepair.portal_jobs.consistency_repair_module', return_value=self.repair).start()
        patch('haprepair.portal_jobs.portal_consistency.validate_complete_report').start()
        self.thread = patch('haprepair.portal_jobs.threading.Thread').start()

    def generate(self):
        arguments = self.thread.call_args.kwargs
        arguments['target'](*arguments['args'])

    def test_approval_calls_local_only_and_child_preserves_dynamic_mode(self):
        self.jobs.approve(self.run['id'], self.run['reportSha256'])
        self.generate()
        self.assertEqual(self.local.calls, 1)
        self.cloud.generate.assert_not_called()
        child = self.jobs.run(self.run['responseRunId'])
        self.assertEqual(child['testMode'], 'three-device-consistency')
        self.assertEqual(child['modelInvocation']['provider'], 'local')
        self.assertEqual(child['parentRunId'], self.run['id'])
        self.assertEqual(child['executionMode'],'parallel')
        self.repair.prepare.assert_called_once()

    def test_source_scope_is_passed_and_bound_before_generation(self):
        scope = {'pages/Main.ets': [[1, 1]]}
        original = self.repair.prepare.side_effect
        def prepare(*args, source_ranges=None, **kwargs):
            original(*args, **kwargs)
            path = Path(args[1])/'model-handoff.json'
            handoff = read(path)
            handoff['source_ranges'] = source_ranges
            path.write_text(json.dumps(handoff))
        self.repair.prepare.side_effect = prepare
        self.jobs.approve(self.run['id'], self.run['reportSha256'], source_ranges=scope)
        self.assertEqual(self.repair.prepare.call_args.kwargs['source_ranges'], scope)
        self.assertEqual(self.run['approval']['sourceRanges'], scope)
        self.jobs.validate_approval(self.run)
        path = Path(self.run['output'])/'repair/model-handoff.json'
        handoff = read(path); handoff['source_ranges'] = {}
        path.write_text(json.dumps(handoff))
        with self.assertRaisesRegex(PortalError, '源码范围'):
            self.jobs.validate_approval(self.run)
        self.generate()
        self.assertEqual(self.local.calls, 0)
        self.cloud.generate.assert_not_called()
        self.assertNotIn('responseRunId', self.run)

    def test_source_scope_on_legacy_mode_refuses_before_preparation(self):
        self.run['testMode'] = 'phone'
        with self.assertRaisesRegex(PortalError, '源码范围'):
            self.jobs.approve(self.run['id'], self.run['reportSha256'], source_ranges={'pages/Main.ets': [[1, 1]]})
        self.repair.prepare.assert_not_called()
        self.thread.assert_not_called()

    def test_sequential_child_preserves_mode_and_new_runs_default_sequential(self):
        self.run['executionMode']='sequential'
        self.jobs.approve(self.run['id'],self.run['reportSha256']);self.generate()
        self.assertEqual(self.jobs.run(self.run['responseRunId'])['executionMode'],'sequential')
        self.jobs.run(self.run['responseRunId']).update(isActive=False,phase='interrupted')
        self.project.update(source=str(self.root/'app'),application={'bundle':'fixture'})
        with patch('haprepair.portal_source.preflight',return_value={'status':'ready','issues':[]}):
            selected=self.jobs.start('p',test_mode='three-device-consistency')
        self.assertEqual(selected['executionMode'],'sequential')
        self.jobs.run(selected['id']).update(isActive=False,phase='interrupted')
        for value in ('invalid','',False,123):
            with self.assertRaises(PortalError):self.jobs.start('p',test_mode='three-device-consistency',execution_mode=value)

    def test_stale_report_and_unconfigured_local_never_dispatch(self):
        self.local.configured = False
        with self.assertRaises(PortalError): self.jobs.approve(self.run['id'],self.run['reportSha256'])
        self.local.configured = True
        self.report.write_text(self.report.read_text(encoding='utf-8')+' ')
        with self.assertRaises(PortalError): self.jobs.approve(self.run['id'],self.run['reportSha256'])
        self.thread.assert_not_called(); self.repair.prepare.assert_not_called()
        self.assertEqual(self.local.calls, 0)

    def test_saved_reply_is_reused_after_link_failure_without_second_request(self):
        self.jobs.approve(self.run['id'], self.run['reportSha256'])
        with patch.object(self.jobs,'_link_model_child',side_effect=RuntimeError('interrupted link')):
            self.generate()
        self.assertEqual(self.run['phase'],'model_error')
        self.local.configured = False
        self.jobs.retry_model(self.run['id'],self.run['reportSha256'])
        self.assertEqual(self.local.calls,1)
        self.assertEqual(self.jobs.run(self.run['responseRunId'])['testMode'],'three-device-consistency')

    def test_retry_after_saved_abstention_requests_fresh_attempt_without_child(self):
        self.jobs.approve(self.run['id'],self.run['reportSha256'])
        def abstain(handoff,directory):
            directory.mkdir(parents=True)
            return dict(response={'rationale':'no grounded fix','edits':[]},invocation={'provider':'local','status':'abstained'})
        with patch.object(self.local,'generate',side_effect=abstain):
            self.generate()
        self.assertEqual(self.run['phase'],'model_error')
        self.jobs.retry_model(self.run['id'],self.run['reportSha256'])
        self.assertNotIn('responseRunId',self.run)
        self.assertEqual(self.run['phase'],'model_generating')
        self.assertEqual(len(self.run['modelAttempts']),2)

    def test_invalid_saved_local_reply_allows_explicit_fresh_attempt(self):
        import hashlib
        from haprepair.portal_local_model import PortalLocalModel
        from haprepair.portal_model import ModelAPIError
        self.jobs.approve(self.run['id'],self.run['reportSha256'])
        def invalid(handoff,directory):
            directory.mkdir(parents=True)
            (directory/'invocation.json').write_text(json.dumps(dict(protocol='ollama',
                handoffSha256=hashlib.sha256(json.dumps(handoff,sort_keys=True).encode()).hexdigest())))
            (directory/'response.json').write_text(json.dumps({'done':False,'message':{'content':'{}'}}))
            raise ModelAPIError('incomplete fixture reply')
        with patch.object(self.local,'generate',side_effect=invalid): self.generate()
        self.assertEqual(self.run['phase'],'model_error')
        with patch.object(self.local,'recover',side_effect=PortalLocalModel().recover):
            self.jobs.retry_model(self.run['id'],self.run['reportSha256'])
        self.assertEqual(len(self.run['modelAttempts']),2)
        self.assertEqual(self.run['phase'],'model_generating')
        self.assertNotIn('responseRunId',self.run)

    def test_dynamic_child_executes_generic_build_and_passes_original_plan(self):
        self.jobs.approve(self.run['id'],self.run['reportSha256']); self.generate()
        child=self.jobs.run(self.run['responseRunId'])
        repair_dir=Path(self.run['output'])/'repair'
        handoff=read(repair_dir/'model-handoff.json'); source=Path(handoff['candidate'])
        hap=source/'fixture.hap'; hap.write_bytes(b'fixture only')
        def build(folder):
            (folder/'build.json').write_text(json.dumps(dict(source=str(source),hap=str(hap))))
        self.repair.build.side_effect=build
        application=dict(bundle='org.example.reader',module='reader',ability='Start',deviceTypes=['phone','tablet','2in1'])
        with patch('haprepair.portal_jobs.portal_application.inspect_project',return_value=application), \
             patch('haprepair.portal_jobs.portal_application.read_hap',return_value=application), \
             patch('haprepair.portal_jobs.portal_three.write_build_baseline'), \
             patch.object(self.jobs,'command',return_value=0) as command, \
             patch.object(self.jobs,'finish_native'):
            self.jobs.execute(child['id'],dict(edits=[{'path':'pages/Main.ets','old':'before','new':'after'}]))
        self.repair.apply.assert_called_once(); self.repair.build.assert_called_once()
        argv=command.call_args.args[0]
        self.assertIn('portal_consistency_job.py', ' '.join(argv))
        self.assertEqual(argv[argv.index('--plan')+1],handoff['plan_path'])

    def test_dynamic_terminal_recovery_runs_acceptance_before_publishing(self):
        self.jobs.approve(self.run['id'],self.run['reportSha256']); self.generate()
        child=self.jobs.run(self.run['responseRunId'])
        parent_dir=Path(self.run['output'])/'repair'
        def accept(folder,path):
            self.assertEqual(folder,parent_dir)
            (folder/'acceptance.json').write_text(json.dumps({'accepted':True}))
        self.repair.accept.side_effect=accept
        with patch('haprepair.portal_jobs.portal_consistency.finish_values',return_value=dict(
                phase='awaiting_review',isActive=False,reportSha256='new',verdict='passed')):
            self.jobs.finish_native(child,0)
        self.assertTrue(child['acceptance']['accepted']); self.repair.accept.assert_called_once()


if __name__=='__main__': unittest.main()
