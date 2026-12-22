"""Exercise the real loopback boundary without devices or deployed models."""
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, MagicMock
import zipfile

from haprepair.portal_jobs import PortalJobs, PortalError
from haprepair.pipeline import IGNORED_SOURCE_NAMES, tree_hashes
from haprepair.testing_portal import PortalServer


class SourceHTTP(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch('haprepair.portal_jobs.ROOT',self.root).start()
        self.jobs=PortalJobs(self.root/'state')
        self.jobs.sources=self.root/'sources'; self.jobs.sources.mkdir()
        self.source=self.root/'app'; self.source.mkdir()
        (self.source/'Main.ets').write_text('original UI')
        self.project=dict(id='p',name='source',source=str(self.source),supported=True,
                          application={'bundle':'org.example.reader'},
                          sourceHashes=tree_hashes(self.source,IGNORED_SOURCE_NAMES))
        self.jobs.data['projects'].append(self.project)
        self.server=PortalServer(('127.0.0.1',0),jobs=self.jobs)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()

    def request(self,path,body=None,token=True):
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        headers={'Origin':f'http://127.0.0.1:{self.server.server_port}'}
        if token: headers['X-HapTest-Token']=self.jobs.token
        if body is not None: headers['Content-Type']='application/json'
        connection.request('POST' if body is not None else 'GET',path,
                           json.dumps(body) if body is not None else None,headers)
        result=connection.getresponse(); data=result.read(); status=result.status
        connection.close(); return status,data

    def test_download_needs_token_and_rechecks_source_even_after_cached_export(self):
        self.assertEqual(self.request('/downloads/projects/p/source.zip')[0],403)
        path='/downloads/projects/p/source.zip?token='+self.jobs.token
        status,data=self.request(path); self.assertEqual(status,200)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(archive.read('Main.ets'),b'original UI')
        (self.source/'Main.ets').write_text('changed after report')
        self.assertEqual(self.request(path)[0],409)

    def test_local_settings_persist_without_cloud_credentials_and_require_csrf(self):
        payload=dict(endpoint='http://127.0.0.1:11435/api/chat',protocol='ollama',model='fixture',visionEnabled=False,requestTimeoutSeconds=600)
        self.assertEqual(self.request('/api/local-model/settings',payload,token=False)[0],403)
        status,data=self.request('/api/local-model/settings',payload)
        self.assertEqual(status,200,data)
        saved=json.loads((self.root/'state/local-model.json').read_text('utf-8'))
        self.assertEqual(saved,payload); self.assertNotIn('apiKey',saved)
        restored=PortalJobs(self.root/'restored')
        (restored.state_dir/'local-model.json').write_text(json.dumps(saved))
        restored=PortalJobs(restored.state_dir)
        self.assertEqual(restored.local_model.public()['model'],'fixture')
        self.assertEqual(restored.local_model.public()['requestTimeoutSeconds'],600)
        self.assertFalse(restored.model.public()['configured'])

    def test_failed_preflight_never_creates_run_or_starts_worker(self):
        with patch('haprepair.portal_source.preflight',return_value=dict(status='blocked',issues=[
                dict(code='missing_sdk',severity='error',message='SDK缺失')])), \
             patch('haprepair.portal_jobs.threading.Thread') as worker:
            with self.assertRaises(PortalError): self.jobs.start('p',test_mode='three-device-consistency')
        worker.assert_not_called(); self.assertEqual(self.jobs.data['runs'],[])

    def test_consistency_prompt_has_explicit_bound_without_changing_legacy_default(self):
        from haprepair.repair import build_prompt
        (self.source/'Main.ets').write_text('x'*190000)
        with self.assertRaises(ValueError): build_prompt(self.source,['Main.ets'],{},'source-only')
        prompt=build_prompt(self.source,['Main.ets'],{},'source-only',source_byte_limit=512000)
        self.assertIn('x'*190000,prompt['messages'][-1]['content'])
        with self.assertRaises(ValueError):
            build_prompt(self.source,['Main.ets'],{},'source-only',source_byte_limit=1000001)


if __name__=='__main__': unittest.main()
