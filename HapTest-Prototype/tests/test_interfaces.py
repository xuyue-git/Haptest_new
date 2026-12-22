from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from haprepair.evidence import capture_haptest
from haprepair.repair import build_prompt, request_model


@contextmanager
def contract_server():
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, body))
            if self.path == '/api/chat':
                result = {'model': body['model'], 'done': True, 'done_reason': 'stop',
                          'message': {'content': json.dumps({'rationale': 'native contract', 'edits': [
                              {'path': 'style.css', 'old': '500px', 'new': '100%'}]})},
                          'prompt_eval_count': 42, 'eval_count': 21}
            elif self.path.endswith('connect'):
                result = {'success': True, 'data': {}}
            else:
                result = {'choices': [{'message': {'content': json.dumps({'rationale': 'contract fixture',
                          'edits': [{'path': 'style.css', 'old': '500px', 'new': '100%'}]})}}],
                          'usage': {'prompt_tokens': 30, 'completion_tokens': 15}}
            self.send_json(result)

        def do_GET(self):
            requests.append((self.path, None))
            if self.path.endswith('screenshot'):
                result = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aK1cAAAAASUVORK5CYII='
            else:
                result = {'windowSize': [390, 844], 'jsonHierarchy': {'id': 'save', '_type': 'Button',
                          'rect': {'x': 10, 'y': 10, 'width': 80, 'height': 30}, 'children': []}}
            self.send_json({'success': True, 'data': result})

        def send_json(self, data):
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class InterfaceTests(unittest.TestCase):
    def test_diagnosis_mode_rejects_model_that_skips_inspection(self):
        with contract_server() as (url, requests), tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'style.css').write_text('.dashboard { width: 600px; }',encoding='utf-8')
            issue={'kind':'horizontal-overflow','node':'dashboard','rect':{'x':0,'y':0,'width':600,'height':100},
                   'matched_rules':[{'stylesheet':'style.css','selector':'.dashboard','declarations':'width: 600px;','conditions':[]}]}
            report={'scenario':'s','viewports':[{'viewport':{'width':390,'height':844},'issues':[issue]}]}
            prompt=build_prompt(root,['style.css'],report,'source-and-diagnosis')
            with patch.dict(os.environ,{'HAPREPAIR_PROVIDER':'ollama','HAPREPAIR_API_URL':url+'/api/chat',
                                        'HAPREPAIR_MODEL':'local-fixture'}):
                with self.assertRaises(ValueError):
                    request_model(prompt)
            self.assertIn('inspection',requests[0][1]['format']['required'])

    def test_ollama_native_structured_output_and_usage(self):
        with contract_server() as (url, requests):
            prompt = {'messages': [{'role': 'user', 'content': 'repair'}], 'source_hashes': {'style.css': 'hash'}}
            with patch.dict(os.environ, {'HAPREPAIR_PROVIDER': 'ollama', 'HAPREPAIR_API_URL': url + '/api/chat',
                                         'HAPREPAIR_MODEL': 'local-fixture'}):
                response = request_model(prompt)
            self.assertEqual(response['answer']['edits'][0]['new'], '100%')
            self.assertEqual(response['usage']['prompt_tokens'], 42)
            self.assertEqual(response['provider'], 'ollama')
            body = requests[0][1]
            self.assertFalse(body['stream'])
            self.assertFalse(body['think'])
            self.assertEqual(body['format']['type'], 'object')
            self.assertEqual(body['options']['temperature'], 0)

    def test_viewer_contract_refreshes_screenshot_before_hierarchy(self):
        with contract_server() as (url, requests), tempfile.TemporaryDirectory() as folder:
            evidence = capture_haptest(url, Path(folder), 's', 'com.example')
            self.assertEqual([p for p, _ in requests], ['/api/harmony/connect', '/api/harmony/screenshot', '/api/harmony/hierarchy'])
            self.assertEqual(evidence['producer'], 'haptest-viewer')
            self.assertTrue((Path(folder) / 'screenshot.png').is_file())

    def test_model_contract_and_ablation_inputs(self):
        with contract_server() as (url, requests), tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'style.css').write_text('width:500px', encoding='utf-8')
            report = {'issues': [{'kind': 'horizontal-overflow'}]}
            prompt = build_prompt(root, ['style.css'], report, 'source-and-evidence')
            plain = build_prompt(root, ['style.css'], report, 'source-only')
            self.assertNotIn('runtime_evidence', json.loads(plain['messages'][1]['content']))
            self.assertEqual(json.loads(prompt['messages'][1]['content'])['runtime_evidence'], report)
            with patch.dict(os.environ, {'HAPREPAIR_API_URL': url + '/v1/chat/completions', 'HAPREPAIR_MODEL': 'contract-fixture'}):
                response = request_model(prompt)
            self.assertEqual(response['usage']['completion_tokens'], 15)
            self.assertEqual(response['answer']['edits'][0]['new'], '100%')
            self.assertEqual(requests[0][1]['temperature'], 0)

    def test_cli_is_available(self):
        result = subprocess.run([sys.executable, '-m', 'haprepair', '--help'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('capture-haptest', result.stdout)
        self.assertIn('propose', result.stdout)

    def test_offline_model_answer_becomes_patch_and_applies_to_working_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source'
            source.mkdir()
            (source / 'style.css').write_text('body {width:500px;}\n', encoding='utf-8')
            (root / 'analysis.json').write_text('{"issues":[]}', encoding='utf-8')
            (root / 'answer.json').write_text(json.dumps({'edits': [{'path': 'style.css', 'old': '500px', 'new': '100%'}]}))
            command = [sys.executable, '-m', 'haprepair', 'propose', '--source', str(source), '--files', 'style.css',
                       '--report', str(root / 'analysis.json'), '--response', str(root / 'answer.json'), '--out', str(root / 'proposal')]
            result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((source / 'style.css').read_text(), 'body {width:500px;}\n')
            original_patch = (root / 'proposal/candidate.patch.json').read_bytes()
            repeated = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(repeated.returncode, 2, 'Existing proposal evidence must not be overwritten')
            self.assertEqual((root / 'proposal/candidate.patch.json').read_bytes(), original_patch)
            result = subprocess.run([sys.executable, '-m', 'haprepair', 'apply', str(root / 'proposal/candidate.patch.json'),
                                     '--source', str(source)], capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((source / 'style.css').read_text(), 'body {width:100%;}\n')

    def test_model_answer_cannot_edit_unlisted_existing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('style.css', 'unlisted.css'):
                (root / name).write_text('width:500px', encoding='utf-8')
            (root / 'analysis.json').write_text('{"issues":[]}', encoding='utf-8')
            (root / 'answer.json').write_text(json.dumps({'edits': [{'path': 'unlisted.css', 'old': '500px', 'new': '100%'}]}))
            result = subprocess.run([sys.executable, '-m', 'haprepair', 'propose', '--source', str(root), '--files', 'style.css',
                       '--report', str(root / 'analysis.json'), '--response', str(root / 'answer.json'), '--out', str(root / 'proposal')],
                       capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 2)
            self.assertFalse((root / 'proposal/candidate.patch.json').exists())
            self.assertEqual((root / 'unlisted.css').read_text(), 'width:500px')


if __name__ == '__main__':
    unittest.main()
