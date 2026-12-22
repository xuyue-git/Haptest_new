import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from haprepair.portal_model import PortalModel, ModelAPIError

KEY = 'sk-test-portal-secret-1234567890'
EDIT = {'rationale':'Refresh saved results.', 'edits':[{'path':'main.ets','old':'old','new':'new'}]}

def envelope(value=EDIT, **changes):
    return dict({'id':'resp_test','model':'gpt-5.4-2026-03-05','status':'completed',
                 'usage':{'input_tokens':100,'output_tokens':20},
                 'output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(value)}]}]}, **changes)

class Reply(io.BytesIO):
    headers = {'x-request-id':'req_test'}

class PortalModelTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict('os.environ',{},clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.model = PortalModel()
        self.handoff = {'source_hashes':{'main.ets':'digest'},'messages':[{'role':'system','content':'Return a minimal repair JSON.'},{'role':'user','content':'Source old; failed freshness check.'}]}

    def configured(self):
        self.model.configure({'apiKey':KEY,'model':'gpt-5.4-2026-03-05'})

    def test_unconfigured_never_calls_network_or_creates_attempt(self):
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.portal_model.urlopen') as send:
            output=Path(folder)/'attempt'
            with self.assertRaises(ModelAPIError): self.model.generate(self.handoff,output)
            self.assertFalse(output.exists()); send.assert_not_called()

    def test_official_request_and_durable_normalized_patch_have_no_secret(self):
        self.configured()
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.portal_model.urlopen',return_value=Reply(json.dumps(envelope()).encode())) as send:
            output=Path(folder)/'attempt'; result=self.model.generate(self.handoff,output)
            request=send.call_args.args[0]; body=json.loads(request.data)
            self.assertEqual(request.full_url,'https://api.openai.com/v1/responses')
            self.assertEqual(request.get_header('Authorization'),'Bearer '+KEY)
            self.assertFalse(body['store']); self.assertEqual(body['max_output_tokens'],8192)
            self.assertTrue(body['text']['format']['strict'])
            self.assertEqual(result['response'],EDIT)
            self.assertEqual(result['invocation']['model'],'gpt-5.4-2026-03-05')
            self.assertEqual(result['invocation']['usage']['input_tokens'],100)
            self.assertEqual(json.loads((output/'parsed-response.json').read_text(encoding='utf-8')),EDIT)
            self.assertTrue((output/'response.json').is_file())
            for path in output.iterdir(): self.assertNotIn(KEY,path.read_text(encoding='utf-8'))
            self.assertNotIn(KEY,json.dumps(self.model.public()))
            with self.assertRaises(ModelAPIError): self.model.generate(self.handoff,output)
            self.assertEqual(send.call_count,1)

    def test_invalid_config_is_atomic_and_blank_key_preserves_secret(self):
        self.configured()
        self.model.configure({'apiKey':'','model':'gpt-5.4'})
        self.assertTrue(self.model.public()['configured'])
        with self.assertRaises(ModelAPIError): self.model.configure({'model':'bad\r\nheader'})
        self.assertEqual(self.model.public()['model'],'gpt-5.4')
        self.model.configure({'clearKey':True})
        self.assertFalse(self.model.public()['configured'])

    def test_http_error_is_not_retried_and_never_saved_with_key(self):
        self.configured()
        error=HTTPError('https://api.openai.com/v1/responses',401,'Unauthorized',{},io.BytesIO(('Bad key '+KEY).encode()))
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.portal_model.urlopen',side_effect=error) as send:
            output=Path(folder)/'attempt'
            with self.assertRaises(ModelAPIError) as raised: self.model.generate(self.handoff,output)
            self.assertIn('401',str(raised.exception)); self.assertEqual(send.call_count,1)
            self.assertNotIn(KEY,str(raised.exception))
            for path in output.iterdir(): self.assertNotIn(KEY,path.read_text(encoding='utf-8'))
            self.assertEqual(json.loads((output/'invocation.json').read_text(encoding='utf-8'))['status'],'error')

    def test_incomplete_refusal_and_invalid_patch_never_become_a_repair(self):
        self.configured()
        responses=[envelope(status='incomplete'),envelope(output=[{'type':'message','content':[{'type':'refusal','refusal':'Cannot comply'}]}]),
                   envelope({'rationale':'bad','edits':[{'path':'../escape.ets','old':'x','new':'y'}]}),
                   envelope({'rationale':'bad','edits':[{'path':'main.ets','old':'x','new':'x'}]})]
        for response in responses:
            with self.subTest(response=response),tempfile.TemporaryDirectory() as folder,patch('haprepair.portal_model.urlopen',return_value=Reply(json.dumps(response).encode())):
                output=Path(folder)/'attempt'
                with self.assertRaises(ModelAPIError): self.model.generate(self.handoff,output)
                self.assertFalse((output/'parsed-response.json').exists())

    def test_model_abstention_is_preserved_as_empty_edits(self):
        self.configured(); abstention={'rationale':'Insufficient evidence','edits':[]}
        with tempfile.TemporaryDirectory() as folder,patch('haprepair.portal_model.urlopen',return_value=Reply(json.dumps(envelope(abstention)).encode())):
            self.assertEqual(self.model.generate(self.handoff,Path(folder)/'attempt')['response'],abstention)

    def test_check_is_an_explicit_small_real_request(self):
        self.configured()
        with patch('haprepair.portal_model.urlopen',return_value=Reply(json.dumps(envelope({'ok':True})).encode())) as send:
            result=self.model.check(); body=json.loads(send.call_args.args[0].data)
            self.assertTrue(result['ok']); self.assertLessEqual(body['max_output_tokens'],128)
            self.assertEqual(send.call_count,1)

    def test_timeout_and_network_failures_are_safe(self):
        self.configured()
        for error in (TimeoutError(KEY), URLError(KEY)):
            with self.subTest(error=type(error).__name__),tempfile.TemporaryDirectory() as folder,patch('haprepair.portal_model.urlopen',side_effect=error) as send:
                with self.assertRaises(ModelAPIError) as raised: self.model.generate(self.handoff,Path(folder)/'attempt')
                self.assertNotIn(KEY,str(raised.exception)); self.assertEqual(send.call_count,1)

if __name__=='__main__': unittest.main()
