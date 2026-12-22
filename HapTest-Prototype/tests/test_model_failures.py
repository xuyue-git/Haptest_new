import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from haprepair.repair import failure_detail, request_model


class ModelFailureTests(unittest.TestCase):
    def response_failure(self, raw, category, prompt=None):
        prompt=prompt or {'messages':[], 'source_hashes':{'app.js':'hash'}}
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'model-response.json'
            opener=Mock();opener.open.return_value.__enter__=Mock(return_value=Mock(read=Mock(return_value=raw)))
            opener.open.return_value.__exit__=Mock(return_value=False)
            with patch.dict(os.environ,{'HAPREPAIR_PROVIDER':'ollama','HAPREPAIR_API_URL':'http://127.0.0.1:11434/api/chat','HAPREPAIR_MODEL':'fixture'}),\
                    patch('haprepair.repair.urllib.request.build_opener',return_value=opener):
                with self.assertRaises(ValueError) as caught:
                    request_model(prompt,target)
            self.assertEqual(target.read_bytes(),raw)
            self.assertEqual(failure_detail(caught.exception,'model-error',True),
                             {'failure_stage':'model-response','failure_kind':category,'response_received':True})

    def test_raw_envelope_and_invalid_answer_have_distinct_failure_records(self):
        self.response_failure(b'  invalid envelope\n','response-envelope')
        self.response_failure(b'{"message":{"content":"not JSON"}}\n','response-schema')
        self.response_failure(b'{"message":{"content":"{\\"edits\\":false}"}}','response-schema')

    def test_received_citation_failure_is_not_transport_failure(self):
        prompt={'mode':'source-and-diagnosis','messages':[{}, {'content':json.dumps({'diagnosis':{'findings':[]}})}],
                'source_hashes':{'app.js':'hash'}}
        raw=json.dumps({'message':{'content':json.dumps({'edits':[]})}},indent=2).encode()
        self.response_failure(raw,'response-inspection',prompt)

    def test_timeout_without_answer_is_not_a_received_response(self):
        for error, kind in ((TimeoutError('timed out'),'model-timeout'),
                            (URLError(TimeoutError('timed out')),'model-timeout'),
                            (URLError('connection refused'),'model-transport')):
            with self.subTest(error=error):
                self.assertEqual(failure_detail(error,'model-error',False),
                                 {'failure_stage':'model-request','failure_kind':kind,'response_received':False})
        self.assertEqual(failure_detail(ValueError('wrong anchor'),'invalid-patch',True)['failure_stage'],'invalid-patch')
