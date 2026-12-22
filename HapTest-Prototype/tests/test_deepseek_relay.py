"""Relay contracts only: dummy keys, mocked transport, zero external requests."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from haprepair.portal_jobs import PortalJobs
from haprepair.portal_model import ModelAPIError

BASE = 'https://diandiangpt.top/v1'
KEY = 'sk-fixture-not-a-real-credential'


class RelayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.jobs = PortalJobs(self.root / 'state')

    def configure(self, **extra):
        payload = dict(provider='deepseek-relay', endpoint=BASE, model='DeepSeek-V4.1-Flash',
                       protocol='openai-compatible', visionEnabled=True, apiKey=KEY)
        try:
            value = self.jobs.configure_local_model(dict(payload, **extra))
        except ValueError:
            self.fail('Dynamic workbench must accept the specified relay configuration')
        return value

    def reply(self):
        return dict(model='DeepSeek-V4.1-Flash', choices=[dict(finish_reason='stop',
                    message=dict(content=json.dumps(dict(rationale='abstain', edits=[]))))],
                    usage=dict(prompt_tokens=12, completion_tokens=8, total_tokens=20))

    def test_settings_persist_no_key_and_restart_does_not_infer(self):
        with patch('haprepair.portal_local_model.build_opener') as transport:
            value = self.configure()
            self.assertTrue(value['configured'])
            self.assertEqual(value['provider'], 'deepseek-relay')
            self.assertEqual(value['endpoint'], BASE + '/chat/completions')
            self.assertEqual(value['maxRequestsPerAction'], 1)
            self.assertNotIn(KEY, json.dumps(value))
            saved = (self.jobs.state_dir / 'local-model.json').read_text(encoding='utf-8')
            self.assertNotIn(KEY, saved)
            restarted = PortalJobs(self.jobs.state_dir)
            self.assertEqual(restarted.local_model.public()['provider'], 'deepseek-relay')
            self.assertFalse(restarted.local_model.public()['configured'])
            transport.assert_not_called()

    def test_auth_stays_on_exact_origin_raw_response_is_redacted_and_no_retry(self):
        self.configure()
        model = self.jobs.local_model
        handoff = dict(messages=[dict(role='user', content='Return JSON edits')], source_hashes={})
        reply = self.reply(); reply['debug_echo'] = KEY
        with patch('haprepair.portal_local_model.build_opener') as transport:
            transport.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(reply).encode()
            result = model.generate(handoff, self.root / 'reply')
            transport.return_value.open.assert_called_once()
            request = transport.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, BASE + '/chat/completions')
            self.assertEqual(request.get_header('Authorization'), 'Bearer ' + KEY)
            self.assertEqual(result['invocation']['provider'], 'deepseek-relay')
            self.assertEqual(result['invocation']['usage']['total_tokens'], 20)
            self.assertNotIn(KEY, json.dumps(result))
        for path in (self.root / 'reply').iterdir():
            self.assertNotIn(KEY.encode(), path.read_bytes(), path.name)
        for endpoint in ('https://example.com/v1', BASE + '?key=bad', 'http://diandiangpt.top/v1',
                         'https://diandiangpt.top.evil/v1'):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                model.configure(dict(endpoint=endpoint, apiKey=KEY))
        error = HTTPError(BASE, 401, 'unauthorized', {}, io.BytesIO(json.dumps({'error':{'message': KEY}}).encode()))
        with patch('haprepair.portal_local_model.build_opener') as transport:
            transport.return_value.open.side_effect = error
            with self.assertRaises(ModelAPIError) as caught:
                model.generate(handoff, self.root / 'error')
            transport.return_value.open.assert_called_once()
            self.assertNotIn(KEY, str(caught.exception))
        for path in (self.root / 'error').iterdir():
            self.assertNotIn(KEY.encode(), path.read_bytes(), path.name)

    def test_json_contract_and_small_explicit_connection_request(self):
        self.configure()
        model = self.jobs.local_model
        handoff = dict(messages=[dict(role='user', content='Return JSON')], reply_tokens=1024,
                       response_schema=dict(type='object', required=['readings']))
        body = model._body(handoff, model.public())
        self.assertEqual(body['response_format'], {'type':'json_object'})
        self.assertEqual(body['thinking'], {'type':'disabled'})
        self.assertEqual(body.get('reasoning_effort'), 'none')
        self.assertEqual(body['max_tokens'], 1024)
        self.assertIn('readings', json.dumps(body['messages']))
        with patch.object(model, '_request', return_value=self.reply()) as request:
            self.assertTrue(model.check()['ok'])
            request.assert_called_once()
            self.assertLessEqual(request.call_args.args[1]['max_tokens'], 128)
            self.assertEqual(request.call_args.args[1].get('reasoning_effort'), 'none')

    def test_request_identifies_workbench_without_impersonating_browser(self):
        self.configure()
        model = self.jobs.local_model
        with patch('haprepair.portal_local_model.build_opener') as transport:
            transport.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(self.reply()).encode()
            self.assertTrue(model.check()['ok'])
        request = transport.return_value.open.call_args.args[0]
        self.assertEqual(request.get_header('User-agent'), 'HapTest-Workbench/0.1')
        transport.return_value.open.assert_called_once()

    def test_failed_connection_reports_usage_and_channel_facts_without_retry_or_body_leak(self):
        self.configure();model=self.jobs.local_model
        raw=self.reply();raw['choices'][0].update(finish_reason='length')
        raw['choices'][0]['message']=dict(content='UNTRUSTED_BODY_'+KEY,reasoning_content='UNTRUSTED_BODY_'+KEY)
        with patch.object(model,'_request',return_value=raw) as request:
            with self.assertRaises(ValueError) as caught:self.jobs.check_local_model()
            request.assert_called_once()
            self.assertEqual(request.call_args.args[1]['max_tokens'],64)
        text=str(caught.exception)
        self.assertIn('total_tokens=20',text);self.assertIn('length',text)
        self.assertIn('正文与推理字段逐字相同',text)
        self.assertNotIn(KEY,text);self.assertNotIn('UNTRUSTED_BODY',text)
        self.assertIsNone(self.jobs.connection_check)

    def test_valid_json_mirrored_to_reasoning_remains_accepted(self):
        self.configure();model=self.jobs.local_model;raw=self.reply()
        raw['choices'][0]['message']['reasoning_content']=raw['choices'][0]['message']['content']
        with patch.object(model,'_request',return_value=raw) as request:result=model.check()
        request.assert_called_once();self.assertTrue(result['ok'])
        self.assertIs(result.get('responseChannels',{}).get('contentReasoningIdentical'),True)
        self.assertEqual(result['usage']['total_tokens'],20)

    def test_connection_transport_failure_does_not_invent_a_received_response_or_usage(self):
        self.configure();model=self.jobs.local_model
        with patch.object(model,'_request',side_effect=ModelAPIError('transport fixture')) as request:
            with self.assertRaises(ModelAPIError) as caught:model.check()
        request.assert_called_once()
        self.assertNotIn('服务回报用量',str(caught.exception))
        self.assertFalse(hasattr(caught.exception,'response_metadata'))

    def test_blank_connection_with_untrusted_metadata_keeps_usage_unknown(self):
        self.configure();model=self.jobs.local_model
        raw=dict(model=KEY,id=KEY,usage={'total_tokens':True,'prompt_tokens':-1,'completion_tokens':'64'},
                 choices=[dict(finish_reason=KEY,message=dict(content=' \n',reasoning_content='private '+KEY))])
        with patch.object(model,'_request',return_value=raw) as request:
            with self.assertRaises(ModelAPIError) as caught:model.check()
        request.assert_called_once();text=str(caught.exception)
        self.assertIn('用量未回报',text);self.assertIn('正文为空白',text)
        self.assertNotIn(KEY,text);self.assertNotIn('private',text)
        metadata=getattr(caught.exception,'response_metadata',{})
        self.assertIs(metadata.get('responseReceived'),True);self.assertIsNone(metadata.get('usage'))
        self.assertNotIn(KEY,json.dumps(metadata))

    def test_connection_error_exposes_status_but_not_untrusted_body_or_credentials(self):
        self.configure()
        model = self.jobs.local_model
        body = io.BytesIO(json.dumps({'error_code': 1010, 'detail': KEY}).encode())
        error = HTTPError(BASE, 403, 'UNTRUSTED_REASON_' + KEY, {}, body)
        with patch('haprepair.portal_local_model.build_opener') as transport:
            transport.return_value.open.side_effect = error
            with self.assertRaises(ModelAPIError) as caught:
                model.check()
        transport.return_value.open.assert_called_once()
        self.assertTrue(body.closed)
        self.assertIn('HTTP 403', str(caught.exception))
        self.assertNotIn(KEY, str(caught.exception))
        self.assertNotIn('UNTRUSTED_REASON', str(caught.exception))

    def test_multiple_batches_stop_before_first_paid_request(self):
        from tests.test_source_batches import SourceBatchTests
        from haprepair.source_batches import prepare
        self.configure()
        model = self.jobs.local_model
        handoff = SourceBatchTests().handoff(); handoff['source_batches'] = prepare(handoff)
        with patch.object(model, '_request', return_value=self.reply()) as request:
            with self.assertRaisesRegex(ValueError, '额度|请求上限'):
                model.generate(handoff, self.root / 'blocked')
            request.assert_not_called()
        for invalid in (True, 0, 257, 1.5):
            with self.subTest(limit=invalid), self.assertRaises(ValueError):
                model.configure(dict(maxRequestsPerAction=invalid))

    def test_explicit_batch_limit_and_recovery_keep_cloud_provenance(self):
        from tests.test_source_batches import SourceBatchTests
        from haprepair.source_batches import prepare
        self.configure()
        model = self.jobs.local_model
        handoff = SourceBatchTests().handoff(); handoff['source_batches'] = prepare(handoff)
        model.configure(dict(maxRequestsPerAction=len(handoff['source_batches'])))
        with patch.object(model, '_request', return_value=self.reply()) as request:
            result = model.generate(handoff, self.root / 'batches')
            self.assertEqual(request.call_count, len(handoff['source_batches']))
            self.assertEqual(result['invocation']['provider'], 'deepseek-relay')
            self.assertEqual(result['invocation']['newRequests'], len(handoff['source_batches']))
            self.assertEqual(model.recover(handoff, self.root / 'batches')['response'], result['response'])
            self.assertEqual(request.call_count, len(handoff['source_batches']))

    def test_visual_three_image_request_saved_revalidation_and_origin_tamper(self):
        from tests.test_visual_consistency import VisualTests, fixture_answer
        helper = VisualTests(); helper.setUp(); self.addCleanup(helper.doCleanups)
        visual = helper.module(); report = helper.report(); handoff = visual.prepare(report, 'entry')
        self.configure()
        model = self.jobs.local_model
        reply = self.reply()
        reply['choices'][0]['message']['content'] = json.dumps(fixture_answer(handoff))
        directory = self.root / 'visual'
        with patch.object(model, '_request', return_value=reply) as request:
            result = visual.invoke(model, handoff, directory)
            request.assert_called_once()
            body = request.call_args.args[1]
            self.assertEqual(sum(item['type'] == 'image_url' for item in body['messages'][-1]['content']), 3)
            self.assertEqual(result['invocation']['provider'], 'deepseek-relay')
            visual.validate_saved(result, report, directory)
            changed = dict(result['invocation'], endpoint='https://example.com/v1/chat/completions')
            (directory / 'invocation.json').write_text(json.dumps(changed), encoding='utf-8')
            with self.assertRaises(ValueError):
                visual.validate_saved(dict(result, invocation=changed), report, directory)
            request.assert_called_once()

    def test_clear_key_cannot_fall_back_to_local_or_send(self):
        self.configure()
        value = self.jobs.configure_local_model(dict(clearKey=True))
        self.assertFalse(value['configured'])
        with patch('haprepair.portal_local_model.build_opener') as transport:
            with self.assertRaises(ValueError):
                self.jobs.local_model.check()
            transport.assert_not_called()

    def test_malformed_saved_settings_and_forged_request_origin_never_send(self):
        self.configure()
        model = self.jobs.local_model
        with patch('haprepair.portal_local_model.build_opener') as transport:
            with self.assertRaises(ValueError):
                model._request(dict(model.public(), endpoint='https://example.com/v1'), {})
            transport.assert_not_called()
            (self.jobs.state_dir / 'local-model.json').write_text('[]', encoding='utf-8')
            restarted = PortalJobs(self.jobs.state_dir)
            self.assertIsNotNone(restarted.local_model_error)
            self.assertFalse(restarted.local_model.public()['configured'])
            transport.assert_not_called()
