import unittest
from haprepair.portal_local_model import PortalLocalModel
class LocalTests(unittest.TestCase):
 def test_wrapped_timeout_keeps_structured_cause_without_private_text(self):
  import json
  from urllib.error import URLError
  from unittest.mock import patch
  m=PortalLocalModel()
  with patch('haprepair.portal_local_model.build_opener') as opener:
   opener.return_value.open.side_effect=URLError(TimeoutError('PRIVATE_TRANSPORT_DETAIL'))
   with self.assertRaises(ValueError) as caught:m._request(m.public(),{})
   opener.return_value.open.assert_called_once()
  metadata=getattr(caught.exception,'response_metadata',{})
  self.assertIs(metadata.get('responseReceived'),False)
  self.assertIsNone(metadata.get('usage'))
  self.assertEqual(metadata.get('transportFailure'),dict(stage='open',exceptionType='URLError',causeType='TimeoutError'))
  self.assertNotIn('PRIVATE',str(caught.exception)+json.dumps(metadata))

 def test_read_and_parse_failures_are_distinct_after_http_headers(self):
  import json
  from unittest.mock import patch
  m=PortalLocalModel()
  for stage,error_type in [('read','TimeoutError'),('save','PermissionError'),('parse','JSONDecodeError')]:
   with self.subTest(stage=stage),patch('haprepair.portal_local_model.build_opener') as opener:
    response=opener.return_value.open.return_value.__enter__.return_value
    attempt=None
    if stage=='read':response.read.side_effect=TimeoutError('PRIVATE_READ_DETAIL')
    elif stage=='save':
     response.read.return_value=b'{}'
     class Destination:
      def __truediv__(self,name):return self
      def write_bytes(self,data):raise PermissionError('PRIVATE_SAVE_DETAIL')
     attempt=Destination()
    else:response.read.return_value=b'not JSON PRIVATE_PARSE_DETAIL'
    with self.assertRaises(ValueError) as caught:m._request(m.public(),{},attempt)
    opener.return_value.open.assert_called_once()
    metadata=getattr(caught.exception,'response_metadata',{})
    self.assertIs(metadata.get('responseReceived'),True)
    self.assertIsNone(metadata.get('usage'))
    self.assertEqual(metadata.get('transportFailure'),dict(stage=stage,exceptionType=error_type,causeType=None))
    self.assertNotIn('PRIVATE',str(caught.exception)+json.dumps(metadata))

 def test_http_failure_keeps_status_even_when_error_body_cannot_be_read(self):
  import io,json
  from urllib.error import HTTPError
  from unittest.mock import patch
  class Broken(io.BytesIO):
   def read(self,*args):raise TimeoutError('PRIVATE_ERROR_BODY')
  m=PortalLocalModel();stream=Broken()
  error=HTTPError(m.public()['endpoint'],502,'PRIVATE_STATUS_TEXT',{},stream)
  with patch('haprepair.portal_local_model.build_opener') as opener:
   opener.return_value.open.side_effect=error
   with self.assertRaises(ValueError) as caught:m._request(m.public(),{})
   opener.return_value.open.assert_called_once()
  self.assertTrue(stream.closed)
  metadata=getattr(caught.exception,'response_metadata',{})
  self.assertIs(metadata.get('responseReceived'),True)
  self.assertEqual(metadata.get('transportFailure'),dict(stage='http_error',exceptionType='HTTPError',causeType=None,httpStatus=502))
  self.assertNotIn('PRIVATE',str(caught.exception)+json.dumps(metadata))

 def test_bounded_request_timeout_defaults_to_180_and_does_not_retry(self):
  from unittest.mock import patch
  m=PortalLocalModel();self.assertEqual(m.public()['requestTimeoutSeconds'],180)
  for invalid in (True,None,'600',0,601,179.5):
   with self.subTest(timeout=invalid),self.assertRaises(ValueError):m.configure(dict(requestTimeoutSeconds=invalid))
  self.assertEqual(m.public()['requestTimeoutSeconds'],180)
  m.configure(dict(requestTimeoutSeconds=600))
  with patch('haprepair.portal_local_model.build_opener') as opener:
   opener.return_value.open.return_value.__enter__.return_value.read.return_value=b'{}'
   self.assertEqual(m._request(m.public(),{'fixture':True}),{})
  self.assertEqual(opener.return_value.open.call_args.kwargs['timeout'],600)
  opener.return_value.open.assert_called_once()
  with patch('haprepair.portal_local_model.build_opener') as opener:
   with self.assertRaises(ValueError):m._request(dict(m.public(),requestTimeoutSeconds=601),{})
   opener.assert_not_called()
 def test_optional_schema_uses_protocol_envelope_without_mutating_handoff(self):
  import copy
  m=PortalLocalModel();m.configure(dict(model='fixture'))
  handoff=dict(messages=[dict(role='user',content='fixture')],reply_tokens=1024,temperature=0,
               response_schema=dict(type='object',properties={'answer':{'type':'string'}},required=['answer'],additionalProperties=False))
  original=copy.deepcopy(handoff)
  body=m._body(handoff,m.public())
  self.assertEqual(body['format'],handoff['response_schema']);self.assertEqual(body['options']['temperature'],0)
  m.configure(dict(protocol='openai-compatible'));body=m._body(handoff,m.public())
  self.assertEqual(body['response_format']['type'],'json_schema')
  self.assertEqual(body['response_format']['json_schema']['schema'],handoff['response_schema'])
  self.assertTrue(body['response_format']['json_schema']['strict']);self.assertEqual(body['temperature'],0)
  body['response_format']['json_schema']['schema']['properties'].clear()
  self.assertEqual(handoff,original)
  for invalid in (None,[],{'type':'array'}):
   with self.subTest(schema=invalid), self.assertRaises(ValueError):m._body(dict(handoff,response_schema=invalid),m.public())
  for invalid in (True,None,float('nan'),float('inf'),-1):
   with self.subTest(temperature=invalid), self.assertRaises(ValueError):m._body(dict(handoff,temperature=invalid),m.public())

 def test_broken_http_error_body_is_closed_and_remains_a_model_error(self):
  import io
  from http.client import IncompleteRead
  from unittest.mock import patch
  from urllib.error import HTTPError
  from haprepair.portal_model import ModelAPIError
  class Broken(io.BytesIO):
   def read(self,*args):raise IncompleteRead(b'PRIVATE_PARTIAL_BODY')
  stream=Broken();m=PortalLocalModel();m.configure(dict(model='fixture'))
  error=HTTPError(m.public()['endpoint'],400,'fixture',{},stream)
  with patch('haprepair.portal_local_model.build_opener') as opener:
   opener.return_value.open.side_effect=error
   with self.assertRaises(ModelAPIError) as caught:m._request(m.public(),{'fixture':True})
  opener.return_value.open.assert_called_once()
  self.assertTrue(stream.closed);self.assertNotIn('PRIVATE',str(caught.exception))

 def test_context_overflow_reports_only_verified_counts_and_preserves_error_without_retry(self):
  import io,json
  from pathlib import Path
  from tempfile import TemporaryDirectory
  from unittest.mock import patch
  from urllib.error import HTTPError
  m=PortalLocalModel();m.configure(dict(model='fixture'))
  for context in (8192,True):
   with self.subTest(context=context), TemporaryDirectory() as folder:
    payload=json.dumps({'error':{'type':'exceed_context_size_error','n_prompt_tokens':9987,
                                'n_ctx':context,'message':'PRIVATE_SOURCE_MUST_NOT_BE_ECHOED'}}).encode()
    error=HTTPError(m.public()['endpoint'],400,'fixture',{},io.BytesIO(payload))
    with patch('haprepair.portal_local_model.build_opener') as opener:
     opener.return_value.open.side_effect=error
     with self.assertRaises(ValueError) as caught:m._request(m.public(),{'fixture':True},Path(folder))
    opener.return_value.open.assert_called_once()
    message=str(caught.exception)
    self.assertNotIn('PRIVATE_SOURCE',message)
    if type(context) is int:
     self.assertIn('9987',message);self.assertIn('8192',message);self.assertIn('上下文',message)
    else:self.assertNotIn('9987',message)
    self.assertEqual((Path(folder)/'response-error.raw').read_bytes(),payload)

 def test_explicit_flipY_preserves_raw_and_changes_only_model_pixel_order(self):
  import base64,hashlib,io
  from PIL import Image
  from tempfile import TemporaryDirectory
  from pathlib import Path
  with TemporaryDirectory() as folder:
   path=Path(folder)/'raw.png'; image=Image.new('RGB',(2,3))
   image.putdata([(255,0,0)]*2+[(0,255,0)]*2+[(0,0,255)]*2);image.save(path)
   raw=path.read_bytes(); model=PortalLocalModel();model.configure(dict(model='fixture',visionEnabled=True))
   item=dict(path=str(path),sha256=hashlib.sha256(raw).hexdigest(),input_transform='flipY')
   handoff=dict(messages=[dict(role='user',content='fixture')],images=[item])
   body=model._body(handoff,model.public())
   decoded=base64.b64decode(body['messages'][-1]['images'][0])
   with Image.open(io.BytesIO(decoded)) as actual:
    self.assertEqual([actual.getpixel((x,y)) for y in range(3) for x in range(2)],
                     [(0,0,255)]*2+[(0,255,0)]*2+[(255,0,0)]*2)
   model.configure(dict(protocol='openai-compatible'))
   content=model._body(handoff,model.public())['messages'][-1]['content']
   self.assertEqual(base64.b64decode(content[-1]['image_url']['url'].split(',',1)[1]),decoded)
   model.configure(dict(protocol='ollama'))
   self.assertEqual(path.read_bytes(),raw)
   item.pop('input_transform')
   self.assertEqual(base64.b64decode(model._body(handoff,model.public())['messages'][-1]['images'][0]),raw)
   item['input_transform']='rotate90'
   with self.assertRaises(ValueError): model._body(handoff,model.public())
 def test_settings(self):
  m=PortalLocalModel(); self.assertFalse(m.public()['configured'])
  for endpoint in ['https://example.com/x','http://user:secret@127.0.0.1/x','http://8.8.8.8/x']:
   with self.assertRaises(ValueError): m.configure({'endpoint':endpoint})
 def test_empty_model(self):
  m=PortalLocalModel(); m.configure({'model':''}); self.assertFalse(m.public()['configured'])

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
class HTTPTests(unittest.TestCase):
 def test_failed_generation_records_channel_facts_without_copying_reasoning_into_metadata(self):
  from unittest.mock import patch
  model=PortalLocalModel();model.configure(dict(model='fixture',protocol='openai-compatible'))
  raw=dict(choices=[dict(finish_reason='length',message=dict(content='analysis only',reasoning_content='analysis only'))])
  with TemporaryDirectory() as tmp:
   folder=Path(tmp)/'attempt'
   with patch.object(model,'_request',return_value=raw) as request:
    with self.assertRaises(ValueError):model.generate({'messages':[{'role':'user','content':'fixture'}],'source_hashes':{}},folder)
   request.assert_called_once()
   invocation=json.loads((folder/'invocation.json').read_text(encoding='utf-8'))
   self.assertEqual(invocation.get('responseChannels'),dict(contentChars=13,reasoningChars=13,contentBlank=False,contentReasoningIdentical=True))
   self.assertNotIn('analysis only',json.dumps(invocation));self.assertFalse((folder/'result.json').exists())

 def test_failed_patch_reply_keeps_reported_usage_without_acceptance_or_retry(self):
  from unittest.mock import patch
  handoff={'messages':[{'role':'user','content':'fixture'}],'source_hashes':{}}
  usage={'prompt_tokens':5846,'completion_tokens':1024,'total_tokens':6870}
  answers=[('length','analysis only'),('stop','not JSON'),
           ('stop',json.dumps({'rationale':'unsafe','edits':[{'path':'outside.ets','old':'a','new':'b'}]}))]
  for index,(reason,content) in enumerate(answers):
   with self.subTest(reason=reason,content=content),TemporaryDirectory() as tmp:
    model=PortalLocalModel();model.configure({'model':'requested-fixture','protocol':'openai-compatible'})
    raw={'id':'response-fixture','model':'reported-fixture','usage':usage,
         'choices':[{'finish_reason':reason,'message':{'content':content}}]}
    folder=Path(tmp)/'attempt'
    with patch.object(model,'_request',return_value=raw) as request:
     with self.assertRaises(ValueError):model.generate(handoff,folder)
     self.assertIsNone(model.recover(handoff,folder));request.assert_called_once()
    invocation=json.loads((folder/'invocation.json').read_text(encoding='utf-8'))
    self.assertEqual(invocation.get('usage'),usage)
    self.assertEqual(invocation.get('model'),'reported-fixture')
    self.assertEqual(invocation.get('responseId'),'response-fixture')
    self.assertEqual(invocation.get('finishReason'),reason)
    self.assertIs(invocation.get('responseReceived'),True)
    self.assertEqual(invocation['status'],'error');self.assertFalse((folder/'result.json').exists())
    self.assertEqual(json.loads((folder/'response.json').read_text(encoding='utf-8')),raw)

 def test_failed_ollama_reply_keeps_counts_and_missing_usage_stays_unknown(self):
  from unittest.mock import patch
  handoff={'messages':[{'role':'user','content':'fixture'}],'source_hashes':{}}
  for counts in ({'prompt_eval_count':35,'eval_count':10},{}):
   with self.subTest(counts=counts),TemporaryDirectory() as tmp:
    model=PortalLocalModel();model.configure({'model':'fixture'})
    raw=dict(done=False,done_reason='length',message={'content':'analysis'},**counts)
    folder=Path(tmp)/'attempt'
    with patch.object(model,'_request',return_value=raw) as request:
     with self.assertRaises(ValueError):model.generate(handoff,folder)
     request.assert_called_once()
    invocation=json.loads((folder/'invocation.json').read_text(encoding='utf-8'))
    self.assertEqual(invocation.get('usage'),counts or None)
    self.assertEqual(invocation.get('finishReason'),'length')
    self.assertIs(invocation.get('responseReceived'),True)
    self.assertEqual(invocation['status'],'error')

 def test_transport_failure_does_not_invent_usage_or_received_response(self):
  from unittest.mock import patch
  from haprepair.portal_model import ModelAPIError
  model=PortalLocalModel();model.configure({'model':'fixture'})
  with TemporaryDirectory() as tmp:
   folder=Path(tmp)/'attempt'
   with patch.object(model,'_request',side_effect=ModelAPIError('transport fixture')) as request:
    with self.assertRaises(ModelAPIError):model.generate({'messages':[{'role':'user','content':'fixture'}]},folder)
    request.assert_called_once()
   invocation=json.loads((folder/'invocation.json').read_text(encoding='utf-8'))
   self.assertIsNone(invocation.get('usage'));self.assertIsNot(invocation.get('responseReceived'),True)
   self.assertEqual(invocation['status'],'error');self.assertFalse((folder/'response.json').exists())

 def test_real_http_records_recovery_and_no_retry(self):
  calls=[]
  class Handler(BaseHTTPRequestHandler):
   def log_message(self,*args): pass
   def do_POST(self):
    calls.append(dict(path=self.path,headers=dict(self.headers),body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
    if self.path=='/redirect': self.send_response(302); self.send_header('Location','/chat'); self.end_headers(); return
    raw=(b'{"done":' if self.path=='/broken' else json.dumps({'done':True,'message':{'content':json.dumps({'rationale':'cannot infer','edits':[]})},'eval_count':7}).encode())
    self.send_response(200); self.end_headers(); self.wfile.write(raw)
  server=ThreadingHTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
  self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
  handoff={'messages':[{'role':'user','content':'fixture'}],'source_hashes':{}}
  with TemporaryDirectory() as tmp:
   m=PortalLocalModel(); endpoint=f'http://127.0.0.1:{server.server_port}'
   m.configure({'endpoint':endpoint+'/chat','model':'fixture'})
   result=m.generate(handoff,Path(tmp)/'ok'); self.assertEqual(result['invocation']['status'],'abstained')
   self.assertEqual(m.recover(handoff,Path(tmp)/'ok')['response']['edits'],[]); self.assertEqual(len(calls),1)
   self.assertNotIn('Authorization',calls[0]['headers']); self.assertFalse(calls[0]['body']['stream'])
   for route in ('redirect','broken'):
    m.configure({'endpoint':endpoint+'/'+route})
    with self.assertRaises(ValueError): m.generate(handoff,Path(tmp)/route)
   self.assertEqual(len(calls),3)
 def test_openai_truncation_and_whitelist(self):
  m=PortalLocalModel(); settings={'protocol':'openai-compatible'}; handoff={'source_hashes':{'a.ets':'hash'}}
  for raw in [{'choices':[{'finish_reason':'length','message':{'content':'{}'}}]}, {'choices':[{'finish_reason':'stop','message':{'content':json.dumps({'rationale':'x','edits':[{'path':'../x','old':'a','new':'b'}]})}}]}]:
   with self.assertRaises(ValueError): m._parse(raw,settings,handoff)
 def test_invalid_saved_response_allows_explicit_new_attempt(self):
  from unittest.mock import patch
  handoff={'messages':[{'role':'user','content':'fixture'}],'source_hashes':{}}
  invalid={'done':False,'message':{'content':'{}'}}
  valid={'done':True,'message':{'content':json.dumps({'rationale':'abstain','edits':[]})}}
  with TemporaryDirectory() as tmp:
   m=PortalLocalModel(); m.configure({'model':'fixture'})
   with patch.object(m,'_request',side_effect=[invalid,valid]) as request:
    first=Path(tmp)/'first'
    with self.assertRaises(ValueError): m.generate(handoff,first)
    self.assertIsNone(m.recover(handoff,first)); self.assertEqual(request.call_count,1)
    self.assertTrue((first/'response.json').exists())
    changed=dict(handoff,source_hashes={'different':'digest'})
    with self.assertRaises(ValueError): m.recover(changed,first)
    result=m.generate(handoff,Path(tmp)/'second'); self.assertEqual(result['invocation']['status'],'abstained'); self.assertEqual(request.call_count,2)
  for choices in ({},'x',[None],None):
   with self.assertRaises(ValueError): m._parse({'choices':choices},{'protocol':'openai-compatible'},handoff)
