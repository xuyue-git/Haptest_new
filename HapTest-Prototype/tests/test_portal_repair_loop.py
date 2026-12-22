"""Workbench page of the repair loop: what a click may start, and where the key goes. No worker, model or emulator is started."""
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

from haprepair import portal_repair_loop as page
from haprepair.portal_jobs import PortalError, PortalJobs
from haprepair.testing_portal import PortalServer

KEY = 'fixture-key-not-real'
PLAN = dict(endpoint='https://diandiangpt.top/v1/chat/completions', model='DeepSeek-V4.1-Flash', maxRequests=3, maxOutputTokens=8192, firstBodySHA256='a'*64, firstBodyBytes=10)


class Worker:
    def __init__(self, command, **options):
        self.command, self.options, self.stdin, self.sent = command, options, io.BytesIO(), b''
        self.stdin.close = lambda: setattr(self, 'sent', self.stdin.getvalue())
        self.code = None

    def poll(self):
        return self.code


class RepairLoopPageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.jobs = PortalJobs(self.root/'state')
        self.loops = page.RepairLoops(self.jobs, self.root/'runs')
        self.folder = self.root/'runs/w1220'
        self.folder.mkdir(parents=True)
        self.workers = []

        def start(command, **options):
            self.workers.append(Worker(command, **options))
            return self.workers[-1]
        starter = patch.object(page.subprocess, 'Popen', start)
        starter.start()
        self.addCleanup(starter.stop)

    def put(self, name, value):
        (self.folder/name).write_text(json.dumps(value), encoding='utf-8')

    def ready(self):
        self.put('plan.json', PLAN)
        self.jobs.configure_local_model(dict(provider='deepseek-relay', apiKey=KEY))

    def test_key_goes_only_to_the_worker_input(self):
        self.ready()
        summary = self.loops.approve('w1220', 'a'*64, 2)
        worker, = self.workers
        self.assertEqual((worker.command[-2:], worker.sent), (['run', 'w1220'], KEY.encode()+b'\n'))
        self.assertNotIn(KEY, json.dumps([worker.command, summary, self.loops.state()], ensure_ascii=False))
        self.assertNotIn('env', worker.options)
        for path in self.root.rglob('*'):
            if path.is_file():
                self.assertNotIn(KEY.encode(), path.read_bytes(), path.name)
        approval = json.loads((self.folder/'approval.json').read_text(encoding='utf-8'))
        self.assertEqual((approval['authorized'], approval['maxRequests'], approval['firstBodySHA256']), (True, 2, 'a'*64))

    def test_second_click_does_not_start_a_second_worker(self):
        self.ready()
        self.loops.approve('w1220', 'a'*64, 2)
        with self.assertRaisesRegex(PortalError, '已有任务在运行'):
            self.loops.approve('w1220', 'a'*64, 2)
        with self.assertRaisesRegex(PortalError, '已有任务在运行'):
            self.loops.detect()
        self.workers[0].code = 1
        with self.assertRaisesRegex(PortalError, '次数不能更改'):
            self.loops.approve('w1220', 'a'*64, 3)
        self.loops.approve('w1220', 'a'*64, 2)
        self.assertEqual(len(self.workers), 2)

    def test_refused_approvals_start_nothing(self):
        self.put('plan.json', PLAN)
        with self.assertRaisesRegex(PortalError, 'API Key'):
            self.loops.approve('w1220', 'a'*64, 1)
        self.ready()
        for body, requests in (('b'*64, 1), ('a'*64, 4), ('a'*64, 0), ('a'*64, True), ('a'*64, '2'), (None, 1)):
            with self.subTest(body=body, requests=requests), self.assertRaisesRegex(PortalError, '与页面显示的请求不符'):
                self.loops.approve('w1220', body, requests)
        self.put('request-1.json', dict(replay='saved.json'))
        with self.assertRaisesRegex(PortalError, '离线演练'):
            self.loops.approve('w1220', 'a'*64, 1)
        (self.folder/'request-1.json').unlink()
        self.put('outcome.json', dict(status='repaired'))
        with self.assertRaisesRegex(PortalError, '已经结束'):
            self.loops.approve('w1220', 'a'*64, 1)
        self.assertEqual((self.workers, (self.folder/'approval.json').exists()), ([], False))

    def test_names_cannot_leave_the_folder(self):
        for name in ('../state', 'w12', '', None, 'W1220', 'missing1'):
            with self.subTest(name=name), self.assertRaises(PortalError):
                self.loops.folder(name)
        with self.assertRaises(PortalError):
            self.loops.picture('w1220', '0', '..')

    def test_page_and_picture_over_http(self):
        self.ready()
        shot = self.folder/'native-walk-0-phone-1/observations/011-page-editor'
        shot.mkdir(parents=True)
        image = Image.new('RGB', (40, 80), 'red')
        image.paste('blue', (0, 40, 40, 80))                              # stored upside down: the bottom half is the top of the screen
        image.save(shot/'native.png')
        self.put('package-0.json', dict(ok=True))
        server = PortalServer(('127.0.0.1', 0), self.jobs)
        server.loops = self.loops
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = f'127.0.0.1:{server.server_port}'

        def call(method, path, body=None, **headers):
            connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
            connection.request(method, path, body, headers)
            answer = connection.getresponse()
            raw = answer.read()
            connection.close()
            return answer.status, raw
        status, raw = call('GET', '/api/repair-loop')
        state = json.loads(raw)
        self.assertEqual((status, state['run']['id'], state['keyReady'], state['run']['rounds'][0]['pictures']), (200, 'w1220', True, ['phone']))
        self.assertNotIn(KEY, raw.decode())
        status, raw = call('GET', '/repair-loop/w1220/0/phone.png')
        with Image.open(io.BytesIO(raw)) as shown:
            self.assertEqual((status, shown.size, shown.getpixel((5, 5))), (200, (40, 40), (0, 0, 255)))
        self.assertEqual(call('GET', '/repair-loop/w1220/0/tablet.png')[0], 404)
        for path in ('/repair-loop', '/repair-loop.js', '/repair-loop.css'):
            self.assertEqual(call('GET', path)[0], 200)
        body = json.dumps(dict(run='w1220', firstBodySHA256='a'*64, maxRequests=1))
        self.assertEqual(call('POST', '/api/repair-loop/approve', body, Origin='http://'+host)[0], 403)
        self.assertEqual(self.workers, [])
        self.assertEqual(call('POST', '/api/repair-loop/approve', body, Origin='http://'+host, **{'X-HapTest-Token': state['csrfToken']})[0], 201)
        self.assertEqual(call('POST', '/api/repair-loop/hold', json.dumps(dict(run='w1220', on=True)), Origin='http://'+host, **{'X-HapTest-Token': state['csrfToken']})[0], 200)
        self.assertTrue((self.folder/'hold').exists())


if __name__ == '__main__':
    unittest.main()
