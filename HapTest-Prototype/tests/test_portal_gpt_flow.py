"""Automatic portal repair uses explicit approval and one API request per attempt."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from haprepair.portal_jobs import PortalError, PortalJobs, read, sha
from haprepair.pipeline import tree_hashes, IGNORED_SOURCE_NAMES
from haprepair.testing_portal import PortalServer


class FakeModel:
    def __init__(self, configured=True):
        self.configured = configured
        self.calls = 0
        self.failure = None

    def public(self):
        return dict(provider='openai', model='test-model', configured=self.configured,
                    endpoint='https://api.openai.com/v1/responses', maxOutputTokens=8192,
                    timeoutSeconds=180, keyStorage='memory')

    def configure(self, payload):
        self.configured = bool(payload.get('apiKey')) and not payload.get('clearKey')
        return self.public()

    def check(self):
        return dict(ok=self.configured, model='test-model', responseId='check-id', usage={})

    def generate(self, handoff, directory):
        self.calls += 1
        directory.mkdir(parents=True, exist_ok=False)
        if self.failure:
            raise self.failure
        return dict(response={'rationale':'fix', 'edits':[dict(path='page.ets', old='old', new='new')]},
                    invocation={'provider':'openai','model':'actual-model','requestedModel':'test-model',
                                'status':'completed','responseId':'resp-1','usage':{'total_tokens':10}})


class AutomaticPortalFlow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch('haprepair.portal_jobs.ROOT', self.root).start()
        self.model = FakeModel()
        self.jobs = PortalJobs(self.root / 'state', model=self.model)
        self.jobs.sources = self.root / 'sources'; self.jobs.sources.mkdir()
        self.project = dict(id='p', name='test', supported=True)
        self.jobs.data['projects'].append(self.project)
        self.run = self.jobs.new_run(self.project)
        source = self.root / 'source'; source.mkdir(); (source / 'page.ets').write_text('old')
        frozen = self.root / 'frozen.py'; frozen.write_text('frozen')
        native = Path(self.run['output']) / 'native'; native.mkdir()
        self.report = native / 'report.json'
        self.report.write_text(json.dumps(dict(finished_at='done', verdict='failed',
            source=str(source), source_hashes=tree_hashes(source, IGNORED_SOURCE_NAMES),
            source_unchanged=True, tests_unchanged=True, test_hashes={'frozen.py':sha(frozen)})))
        self.run.update(phase='awaiting_review', isActive=False, reportSha256=sha(self.report))
        self.module = MagicMock()
        self.module.complete_observations.return_value = True
        def prepare(baseline, directory, candidate):
            directory.mkdir(); candidate.mkdir()
            (directory / 'model-handoff.json').write_text(json.dumps(dict(candidate=str(candidate),
                messages=[{'role':'user','content':'repair'}], source_hashes={'page.ets':sha(source / 'page.ets')},
                collaboration='Attended Codex; no model API request')))
        self.module.prepare.side_effect = prepare
        patch('haprepair.portal_jobs.repair_module', return_value=self.module).start()
        self.thread_patcher = patch('haprepair.portal_jobs.threading.Thread')
        self.thread = self.thread_patcher.start()

    def approve(self):
        return self.jobs.approve(self.run['id'], self.run['reportSha256'])

    def generate(self):
        target = self.thread.call_args.kwargs['target']
        args = self.thread.call_args.kwargs['args']
        target(*args)

    def test_unconfigured_model_does_not_approve_or_prepare(self):
        self.model.configured = False
        with self.assertRaisesRegex(PortalError, 'API'):
            self.approve()
        self.module.prepare.assert_not_called()
        self.assertIsNone(self.run['approval'])
        self.assertEqual(self.run['phase'], 'awaiting_review')
        self.assertEqual(self.model.calls, 0)

    def test_approval_calls_model_once_and_links_exactly_one_automatic_child(self):
        result = self.approve()
        self.assertEqual(result['phase'], 'model_generating')
        self.assertEqual(self.model.calls, 0)
        with self.assertRaises(PortalError): self.approve()
        with self.assertRaises(PortalError): self.jobs.response(self.run['id'], {'edits':[{}]})
        self.generate()
        self.assertEqual(self.model.calls, 1)
        children = [r for r in self.jobs.data['runs'] if r.get('parentRunId') == self.run['id']]
        self.assertEqual(len(children), 1)
        self.assertEqual(self.run['responseRunId'], children[0]['id'])
        self.assertEqual(children[0]['repairMode'], 'automatic')
        self.assertEqual(self.thread.call_args.kwargs['target'], self.jobs.execute)
        self.assertEqual(children[0]['modelInvocation']['model'], 'actual-model')
        self.assertIn('Responses API', read(Path(self.run['output']) / 'repair/model-handoff.json')['collaboration'])
        self.assertNotIn('Attended', json.dumps(read(Path(self.run['output']) / 'repair/model-handoff.json')))

    def test_model_error_requires_explicit_hash_bound_retry(self):
        from haprepair.portal_model import ModelAPIError
        self.model.failure = ModelAPIError('API unavailable')
        self.approve(); self.generate()
        self.assertEqual(self.run['phase'], 'model_error')
        self.assertEqual(self.model.calls, 1)
        self.jobs.state(); self.jobs.state()
        self.assertEqual(self.model.calls, 1)
        with self.assertRaises(PortalError): self.jobs.retry_model(self.run['id'], 'wrong')
        self.model.failure = None
        self.jobs.retry_model(self.run['id'], self.run['reportSha256'])
        with self.assertRaises(PortalError): self.jobs.retry_model(self.run['id'], self.run['reportSha256'])
        self.generate()
        self.assertEqual(self.model.calls, 2)
        self.assertEqual(len(self.run['modelAttempts']), 2)

    def test_saved_output_recovers_without_paid_recall_after_link_failure(self):
        self.approve()
        with patch.object(self.jobs, '_link_model_child', side_effect=RuntimeError('simulated crash')):
            self.generate()
        self.assertEqual(self.model.calls, 1)
        self.jobs.save()
        restarted_model = FakeModel(configured=False)
        restarted = PortalJobs(self.jobs.state_dir, model=restarted_model)
        restarted.sources = self.jobs.sources
        restored = restarted.run(self.run['id'])
        self.assertEqual(restored['phase'], 'model_error')
        resumed = restarted.retry_model(restored['id'], restored['reportSha256'])
        self.assertEqual(resumed['responseRunId'], restored['responseRunId'])
        self.assertEqual(restarted_model.calls, 0)
        self.assertEqual(len([r for r in restarted.data['runs'] if r.get('parentRunId') == restored['id']]), 1)
        self.assertEqual(restored['modelAttempts'][-1]['status'], 'completed')
        self.assertNotIn('error', restored['modelAttempts'][-1])
        handoff = read(Path(restored['output']) / 'repair/model-handoff.json')
        self.assertEqual(handoff['modelInvocation']['responseId'], 'resp-1')
        with self.assertRaises(PortalError): restarted.retry_model(restored['id'], restored['reportSha256'])

    def test_raw_response_recovers_when_result_publication_was_interrupted(self):
        from haprepair.portal_model import ModelAPIError
        normalized = {'rationale':'fix', 'edits':[{'path':'page.ets','old':'old','new':'new'}]}
        raw = {'status':'completed','id':'raw-response','model':'actual-model','usage':{'total_tokens':12},
               'output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(normalized)}]}]}
        def interrupted(handoff, directory):
            self.model.calls += 1; directory.mkdir(parents=True)
            (directory / 'response.json').write_text(json.dumps(raw))
            (directory / 'invocation.json').write_text(json.dumps(dict(provider='openai',
                status='requesting', requestedModel='test-model', model='test-model')))
            raise ModelAPIError('process stopped before parsing saved output')
        self.model.generate = interrupted
        self.approve(); self.generate(); self.model.configured = False
        self.jobs.retry_model(self.run['id'], self.run['reportSha256'])
        self.assertEqual(self.model.calls, 1)
        child = self.jobs.run(self.run['responseRunId'])
        self.assertEqual(child['modelInvocation']['responseId'], 'raw-response')
        self.assertEqual(child['modelInvocation']['status'], 'completed')
        self.assertTrue(self.jobs._saved_model_result(self.run))

    def test_actual_client_contract_saves_response_and_automatically_links_child(self):
        import io
        from haprepair.portal_model import PortalModel
        actual = PortalModel(); actual.configure({'apiKey':'sk-contract-secret'})
        self.jobs.model = actual
        raw = dict(status='completed', id='contract-response', model='actual-model', usage={},
            output=[{'type':'message','content':[{'type':'output_text','text':json.dumps(dict(
                rationale='fix', edits=[{'path':'page.ets','old':'old','new':'new'}]))}]}])
        with patch('haprepair.portal_model.urlopen', return_value=io.BytesIO(json.dumps(raw).encode())) as request:
            self.approve(); self.generate()
        request.assert_called_once()
        child = self.jobs.run(self.run['responseRunId'])
        self.assertEqual(child['modelInvocation']['responseId'], 'contract-response')
        directory = self.jobs._attempt_dir(self.run, self.run['modelAttempts'][-1])
        self.assertEqual(read(directory / 'response.json'), raw)
        self.assertNotIn('sk-contract-secret', json.dumps(read(self.jobs.state_dir / 'state.json')))

    def test_restart_never_replays_inflight_request(self):
        self.approve(); self.jobs.save()
        restarted = PortalJobs(self.jobs.state_dir, model=self.model)
        self.assertEqual(restarted.run(self.run['id'])['phase'], 'model_error')
        self.assertEqual(self.model.calls, 0)
        self.assertFalse(restarted.run(self.run['id'])['isActive'])

    def test_restart_resumes_same_linked_child_before_apply_without_recalling_api(self):
        self.approve(); self.generate()
        child_id = self.run['responseRunId']
        self.jobs.save()
        restarted_model = FakeModel(configured=False)
        restarted = PortalJobs(self.jobs.state_dir, model=restarted_model)
        resumed = restarted.retry_model(self.run['id'], self.run['reportSha256'])
        self.assertEqual(resumed['responseRunId'], child_id)
        self.assertEqual(len(restarted.data['runs']), 2)
        self.assertEqual(restarted_model.calls, 0)
        self.assertEqual(self.thread.call_args.kwargs['args'][0], child_id)

    def test_empty_edits_preserve_response_and_require_explicit_paid_retry(self):
        def abstain(handoff, directory):
            self.model.calls += 1; directory.mkdir(parents=True)
            return dict(response={'rationale':'insufficient evidence','edits':[]},
                        invocation={'model':'test-model','responseId':'abstained','status':'completed'})
        self.model.generate = abstain
        self.approve(); self.generate()
        self.assertEqual(self.run['phase'], 'model_error')
        self.assertNotIn('responseRunId', self.run)
        self.assertEqual(len(self.jobs.data['runs']), 1)
        attempt = self.jobs._attempt_dir(self.run, self.run['modelAttempts'][-1])
        self.assertEqual(read(attempt / 'result.json')['response']['edits'], [])
        self.assertEqual(self.model.calls, 1)

    def test_failed_request_metadata_is_exposed_without_stale_prior_invocation(self):
        from haprepair.portal_model import ModelAPIError
        def fail(handoff, directory):
            directory.mkdir(parents=True)
            (directory / 'invocation.json').write_text(json.dumps(dict(status='incomplete',
                model='actual-model', responseId='failed-response', usage={'output_tokens':8192})))
            raise ModelAPIError('output limit')
        self.model.generate = fail
        self.approve(); self.generate()
        self.assertEqual(self.run['modelInvocation']['responseId'], 'failed-response')
        self.jobs.retry_model(self.run['id'], self.run['reportSha256'])
        self.assertIsNone(self.run['modelInvocation'])

    def test_model_network_wait_never_holds_state_lock(self):
        self.approve()
        target = self.thread.call_args.kwargs['target']; args = self.thread.call_args.kwargs['args']
        self.thread_patcher.stop()
        entered = threading.Event(); release = threading.Event()
        original = self.model.generate
        def block(handoff, directory):
            entered.set(); release.wait(3)
            return original(handoff, directory)
        self.model.generate = block
        # No apply/build/native work is allowed in this fixture.
        with patch.object(self.jobs, 'execute'):
            worker = threading.Thread(target=target, args=args, daemon=True); worker.start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(self.jobs.lock.acquire(timeout=.2), 'network call holds state lock')
                self.jobs.lock.release()
                self.assertEqual(self.jobs.state()['activeRunId'], self.run['id'])
            finally:
                release.set(); worker.join(2)

    def test_already_claimed_worker_cannot_send_another_request(self):
        self.approve()
        attempt = self.run['modelAttempts'][-1]
        attempt['status'] = 'generating'
        self.jobs.generate_model(self.run['id'], attempt['id'])
        self.assertEqual(self.model.calls, 0)

    def test_automatic_patch_metadata_overrides_helpers_attended_origin(self):
        self.approve(); self.generate()
        child = self.jobs.run(self.run['responseRunId'])
        directory = Path(self.run['output']) / 'repair'
        def apply(directory, response):
            (directory / 'patch.json').write_text(json.dumps({'origin':'attended-codex-harmony-report-response'}))
        self.module.apply.side_effect = apply
        self.module.build.side_effect = RuntimeError('stop before device')
        self.jobs.execute(child['id'], {'edits':[{}]})
        exported = read(directory / 'patch.json')
        self.assertEqual(exported['origin'], 'openai-responses-api-harmony-report-response')
        self.assertEqual(exported['modelInvocation']['responseId'], 'resp-1')

    def test_automatic_acceptance_keeps_guards_and_records_actual_api_invocation(self):
        self.approve(); self.generate()
        child = self.jobs.run(self.run['responseRunId'])
        native = Path(child['output']) / 'native'; native.mkdir()
        report = native / 'report.json'
        report.write_text(json.dumps(dict(finished_at='done', verdict='failed',
            tests_unchanged=True, source_unchanged=True, checks=[{'status':'failed'}])))
        repair = Path(self.run['output']) / 'repair'
        def accept(directory, report):
            (directory / 'acceptance.json').write_text(json.dumps(dict(accepted=False,
                guards={'same_frozen_tests':True}, collaboration='Attended current Codex response')))
            raise SystemExit(2)
        self.module.accept.side_effect = accept
        self.jobs.finish_native(child, 1)
        acceptance = read(repair / 'acceptance.json')
        self.assertEqual(acceptance['guards'], {'same_frozen_tests':True})
        self.assertIn('Responses API', acceptance['collaboration'])
        self.assertEqual(acceptance['modelInvocation']['model'], 'actual-model')

    def test_thread_start_failure_keeps_saved_response_resumable_without_paid_recall(self):
        self.approve()
        self.thread.return_value.start.side_effect = RuntimeError('cannot start child thread')
        self.generate()
        self.assertEqual(self.run['phase'], 'model_error')
        child = self.jobs.run(self.run['responseRunId'])
        self.assertFalse(child['isActive'])
        self.assertEqual(child['phase'], 'interrupted')
        self.thread.return_value.start.side_effect = None
        self.jobs.retry_model(self.run['id'], self.run['reportSha256'])
        self.assertEqual(self.run['responseRunId'], child['id'])
        self.assertEqual(self.model.calls, 1)

    def test_http_model_settings_and_check_obey_existing_csrf_boundary(self):
        self.thread_patcher.stop()
        server = PortalServer(('127.0.0.1', 0), self.jobs)
        server_thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval':.01}, daemon=True)
        server_thread.start()
        try:
            port = server.server_port
            def post(route, payload, authorized=True):
                connection = http.client.HTTPConnection('127.0.0.1', port)
                headers = {'Content-Type':'application/json'}
                if authorized: headers.update(Origin=f'http://127.0.0.1:{port}', **{'X-HapTest-Token':self.jobs.token})
                connection.request('POST', route, json.dumps(payload), headers)
                response = connection.getresponse(); body = json.loads(response.read()); connection.close()
                return response.status, body
            self.assertEqual(post('/api/model/settings', {'apiKey':'secret'}, False)[0], 403)
            status, body = post('/api/model/settings', {'apiKey':'secret'})
            self.assertEqual(status, 200); self.assertTrue(body['model']['configured'])
            self.assertNotIn('secret', json.dumps(body))
            self.assertEqual(post('/api/model/check', {})[1]['ok'], True)
            self.assertEqual(self.jobs.state()['model']['model'], 'test-model')
        finally:
            server.shutdown(); server.server_close(); server_thread.join(2)


if __name__ == '__main__': unittest.main()
