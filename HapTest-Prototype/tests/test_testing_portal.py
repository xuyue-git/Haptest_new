import io
import tempfile
import unittest
import zipfile
import json
import threading
import http.client
import os
import subprocess
from unittest.mock import patch
from pathlib import Path

from haprepair.portal_jobs import PortalJobs, PortalError, extract_zip, repair_module, sha, ROOT, SCOPE
from haprepair.pipeline import tree_hashes, IGNORED_SOURCE_NAMES
from haprepair.testing_portal import PortalServer


def archive(*names):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as output:
        for name in names:
            output.writestr(name, 'data')
    return stream.getvalue()


class PortalGuards(unittest.TestCase):
    def test_identity_route_avoids_full_report_state_and_checks_host(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from haprepair.testing_portal import PortalHandler
        jobs=SimpleNamespace(token='fixture-token',state=Mock(side_effect=AssertionError('Heavy state must not be read')))
        def get(host):
            handler=PortalHandler.__new__(PortalHandler)
            handler.server=SimpleNamespace(server_port=61997,jobs=jobs)
            handler.headers={'Host':host};handler.path='/api/identity'
            handler.request_version='HTTP/1.1';handler.requestline='GET /api/identity HTTP/1.1'
            handler.command='GET';handler.wfile=io.BytesIO();handler.do_GET()
            head,body=handler.wfile.getvalue().split(b'\r\n\r\n',1)
            return int(head.split(b' ')[1]),json.loads(body)
        status,body=get('127.0.0.1:61997')
        self.assertEqual(status,200)
        from haprepair.portal_consistency import SCOPE as consistency_scope
        self.assertEqual(body,dict(scope=consistency_scope,csrfToken=jobs.token))
        self.assertEqual(get('evil.example')[0],403)
        jobs.state.assert_not_called()

    def test_cli_reuses_verified_existing_server_after_windows_state_lease_collision(self):
        from scripts import testing_portal as cli
        from haprepair.portal_consistency import SCOPE as consistency_scope
        self.assertEqual(cli.SCOPE,consistency_scope)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root / 'out').mkdir()
            metadata = dict(pid=123, url='http://127.0.0.1:61880', root=str(root))
            (root / 'out/testing-portal-server.json').write_text(json.dumps(metadata))
            collision = RuntimeError('工作台数据目录已被另一服务占用，请使用已有页面或独立 --state-dir。')
            with patch.object(cli, 'ROOT', root), patch.object(cli, 'create_server', side_effect=collision), patch.object(cli, 'urlopen') as connect, patch('sys.argv', ['testing_portal.py','--port','61880']), patch('sys.stdout', new_callable=io.StringIO) as printed:
                response = connect.return_value.__enter__.return_value
                response.headers = {'Server':'HapTestPortal/1 Python/3'}
                response.read.return_value = json.dumps(dict(scope=cli.SCOPE, csrfToken='token')).encode()
                cli.main()
                self.assertTrue(json.loads(printed.getvalue())['reused'])
                connect.assert_called_once_with(metadata['url'] + '/api/identity', timeout=3)
                response.headers = {'Server':'UnrelatedServer'}
                with self.assertRaisesRegex(RuntimeError, 'another service'):
                    cli.main()
            with patch.object(cli, 'create_server', side_effect=RuntimeError('unexpected startup failure')), patch('sys.argv', ['testing_portal.py']):
                with self.assertRaisesRegex(RuntimeError, 'unexpected startup failure'):
                    cli.main()

    def test_two_servers_cannot_share_state_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            first = PortalServer(('127.0.0.1', 0), state_dir=Path(folder))
            try:
                first.jobs.data['runs'] = [{'id':'owned', 'phase':'building', 'isActive':True}]
                first.jobs.save()
                with self.assertRaisesRegex(RuntimeError, '另一服务占用'):
                    PortalServer(('127.0.0.1', 0), state_dir=Path(folder))
                self.assertTrue(json.loads((Path(folder) / 'state.json').read_text(encoding='utf-8'))['runs'][0]['isActive'])
            finally:
                first.server_close()
            replacement = PortalServer(('127.0.0.1', 0), state_dir=Path(folder))
            try:
                self.assertEqual(replacement.jobs.data['runs'][0]['phase'], 'interrupted')
            finally:
                replacement.server_close()

    def test_recovered_child_retest_runs_existing_acceptance_guards(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder)); project = {'id':'p','name':'test'}
            parent = jobs.new_run(project); parent.update(phase='awaiting_model_response', isActive=False)
            child = jobs.new_run(project, parent['id']); child.update(phase='interrupted', isActive=False)
            output = Path(child['output']); native = output / 'native'; native.mkdir()
            report = native / 'report.json'; report.write_text(json.dumps(self.complete_report()))
            (output / 'device-worker.json').write_text(json.dumps({'phase':'finished','returncode':1,'finishedAt':'done'}))
            repair_dir = Path(parent['output']) / 'repair'; repair_dir.mkdir()
            expected = {'accepted':False,'guards':{'all_eight_business_checks_pass':False}}
            def accept(directory, retest):
                self.assertEqual(directory, repair_dir); self.assertEqual(retest, report)
                self.assertEqual(child['phase'], 'interrupted')
                persisted = json.loads((Path(folder) / 'state.json').read_text(encoding='utf-8'))
                persisted_child = next(item for item in persisted['runs'] if item['id'] == child['id'])
                self.assertNotEqual(persisted_child['phase'], 'awaiting_review')
                (directory / 'acceptance.json').write_text(json.dumps(expected))
                raise SystemExit(2)
            module = repair_module()
            with patch('haprepair.portal_jobs.repair_module', return_value=module), patch.object(module,'accept',side_effect=accept) as verify:
                restored = jobs.public_run(child)
                self.assertEqual(restored['phase'],'awaiting_review')
                self.assertEqual(restored['acceptance'],expected)
                jobs.public_run(child)
                verify.assert_called_once()

    def test_supervisor_process_is_detached_from_server_console(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder))
            with patch('haprepair.portal_jobs.subprocess.Popen') as launch:
                launch.return_value.wait.return_value = 0
                jobs.command(['python', str(ROOT / 'scripts/portal_native_job.py')], ROOT, Path(folder) / 'worker.log', timeout=1800)
                kwargs = launch.call_args.kwargs
                if os.name == 'nt':
                    self.assertEqual(kwargs['creationflags'], subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
                else:
                    self.assertTrue(kwargs['start_new_session'])
                launch.return_value.wait.assert_called_once_with(timeout=1800)

    def complete_report(self):
        return dict(finished_at='done', verdict='failed', tests_unchanged=True, source_unchanged=True,
                    actions=[{'delivered':True}], checks=[dict(id=name, expected={'x':1}, actual={'x':0},
                    passed=False, status='failed', error=None) for name in repair_module().TASKS])

    def test_native_error_report_is_not_awaiting_review(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder)); run = jobs.new_run({'id':'p','name':'test'})
            native = Path(run['output']) / 'native'; native.mkdir()
            report_path = native / 'report.json'
            for report, code in [(dict(self.complete_report(), verdict='error'),2), (self.complete_report(),2),
                                 (dict(self.complete_report(), checks=[]),1)]:
                report_path.write_text(json.dumps(report))
                jobs.finish_native(run, code)
                self.assertEqual(run['phase'], 'error')
                self.assertFalse(run['isActive'])
            report_path.write_text(json.dumps(self.complete_report()))
            jobs.finish_native(run, 1)
            self.assertEqual(run['phase'], 'awaiting_review')

    def test_orphan_worker_recovery_requires_live_owned_pid_or_finished_record(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder)); run = jobs.new_run({'id':'p','name':'test'})
            output = Path(run['output']); metadata = output / 'device-worker.json'
            metadata.write_text(json.dumps({'pid':123,'phase':'testing','message':'实际原生测试中'}))
            run.update(phase='interrupted',isActive=False)
            with patch('haprepair.portal_jobs.worker_alive', return_value=True):
                actual = jobs.public_run(run)
                self.assertEqual(actual['phase'],'testing'); self.assertTrue(actual['isActive'])
                self.assertEqual(jobs.state()['activeRunId'], run['id'])
            with patch('haprepair.portal_jobs.worker_alive', return_value=False):
                actual = jobs.public_run(run)
                self.assertEqual(actual['phase'],'interrupted'); self.assertFalse(actual['isActive'])
            native = output / 'native'; native.mkdir(); (native / 'report.json').write_text(json.dumps(self.complete_report()))
            # A report alone cannot prove the independent worker completed.
            with patch('haprepair.portal_jobs.worker_alive', return_value=False):
                self.assertEqual(jobs.public_run(run)['phase'], 'interrupted')
            metadata.write_text(json.dumps({'pid':123,'phase':'finished','returncode':1,'finishedAt':'done'}))
            actual = jobs.public_run(run)
            self.assertEqual(actual['phase'],'awaiting_review'); self.assertTrue(actual['reportSha256'])

    def test_zip_rejects_escape_alias_and_duplicate(self):
        for names in [('a/../../escape',), ('CON.txt',), ('a.',), ('A', 'a'), ('C:/a',)]:
            with self.subTest(names=names), tempfile.TemporaryDirectory() as folder:
                with self.assertRaises(PortalError):
                    extract_zip(archive(*names), Path(folder))
        # Windows ZipInfo normalizes backslashes while writing; malicious ZIPs need not.
        raw = archive('a/b').replace(b'a/b', b'a' + bytes([92]) + b'b')
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(PortalError): extract_zip(raw, Path(folder))

    def test_zip_rejects_symlink(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as output:
            item = zipfile.ZipInfo('link'); item.external_attr = 0o120777 << 16
            output.writestr(item, 'target')
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(PortalError):
                extract_zip(stream.getvalue(), Path(folder))

    def test_zip_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch('haprepair.portal_jobs.MAX_ZIP', 2):
                with self.assertRaises(PortalError): extract_zip(archive('a'), Path(folder))
            with patch('haprepair.portal_jobs.MAX_EXPANDED', 2):
                with self.assertRaises(PortalError): extract_zip(archive('a'), Path(folder))

    def test_unsupported_cannot_start_and_response_needs_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(state_dir=Path(folder))
            jobs.sources = Path(folder) / 'sources'; jobs.sources.mkdir()
            project = jobs.upload(archive('hello.txt'), 'hello.zip')
            self.assertFalse(project['supported'])
            with self.assertRaises(PortalError): jobs.start(project['id'])
            with self.assertRaises(PortalError): jobs.response('unknown', {})

    def test_restart_marks_active_interrupted(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(state_dir=Path(folder))
            jobs.data['runs'] = [{'id':'r', 'isActive':True, 'phase':'building'}]
            jobs.save()
            resumed = PortalJobs(state_dir=Path(folder))
            self.assertEqual(resumed.data['runs'][0]['phase'], 'interrupted')
            self.assertFalse(resumed.data['runs'][0]['isActive'])

    def test_only_one_job_and_report_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder))
            project = {'id':'p', 'name':'test', 'supported': True}
            jobs.data['projects'].append(project)
            first = jobs.new_run(project)
            with self.assertRaises(PortalError): jobs.new_run(project)
            first.update(isActive=False, phase='awaiting_review', reportSha256='fake')
            with self.assertRaises(PortalError): jobs.approve(first['id'], 'fake')
            with self.assertRaises(PortalError): jobs.response(first['id'], {'edits': []})
            with self.assertRaises(PortalError): jobs.artifact('/artifacts/' + first['id'] + '/native/../../../../pyproject.toml')

    def test_changed_report_prevents_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder)); project = {'id':'p','name':'test'}
            run = jobs.new_run(project)
            native = Path(run['output']) / 'native'; native.mkdir()
            (native / 'report.json').write_text('{}')
            run.update(isActive=False, phase='awaiting_review', reportSha256='different')
            with self.assertRaisesRegex(PortalError, '变化'):
                jobs.valid_report(run)

    def test_review_binds_complete_report_source_and_tests(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder)); project = {'id':'p','name':'test'}
            run = jobs.new_run(project)
            source = Path(folder) / 'source'; source.mkdir(); (source / 'page.ets').write_text('original')
            native = Path(run['output']) / 'native'; native.mkdir()
            module = repair_module()
            report = dict(finished_at='complete', verdict='failed', source=str(source),
                          source_hashes=tree_hashes(source, IGNORED_SOURCE_NAMES), source_unchanged=True,
                          tests_unchanged=True, test_hashes={'tests/test_testing_portal.py':sha(ROOT / 'tests/test_testing_portal.py')},
                          actions=[{'delivered':True}], checks=[dict(id=name, expected={'value':1}, actual={'value':0}, passed=False, status='failed', error=None) for name in module.TASKS])
            path = native / 'report.json'; path.write_text(json.dumps(report))
            run.update(isActive=False, phase='awaiting_review', reportSha256=sha(path))
            self.assertEqual(jobs.valid_report(run), path)
            # Historical attended responses remain usable only when explicitly
            # identified as manual; new approvals use the automatic API path.
            run.update(phase='awaiting_model_response', repairMode='manual',
                       approval={'reportSha256':run['reportSha256'], 'approvedAt':'historical'})
            reviewed = jobs.public_run(run)
            self.assertTrue(reviewed['canImportResponse'])
            (source / 'page.ets').write_text('changed')
            with self.assertRaisesRegex(PortalError, '源码已变化'):
                jobs.response(run['id'], {'edits':[{}]})
            (source / 'page.ets').write_text('original')
            path.write_text(json.dumps(dict(report, verdict='passed')))
            with self.assertRaisesRegex(PortalError, '变化'):
                jobs.response(run['id'], {'edits':[{}]})

    def test_http_requires_host_origin_and_token(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder)); server = PortalServer(('127.0.0.1', 0), jobs)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                port = server.server_port
                def request(headers):
                    connection = http.client.HTTPConnection('127.0.0.1', port)
                    connection.request('POST', '/api/projects/sample', '{}', headers)
                    response = connection.getresponse(); status = response.status
                    response.read(); connection.close(); return status
                self.assertEqual(request({}), 403)
                self.assertEqual(request({'Origin':f'http://127.0.0.1:{port}'}),403)
                self.assertEqual(request({'Origin':'https://evil.example','X-HapTest-Token':jobs.token}),403)
                self.assertEqual(request({'Host':'evil.example','Origin':f'http://127.0.0.1:{port}','X-HapTest-Token':jobs.token}),403)
                with patch.object(jobs, 'sample', return_value={'id':'sample'}):
                    self.assertEqual(request({'Origin':f'http://127.0.0.1:{port}','X-HapTest-Token':jobs.token}),201)
            finally:
                server.shutdown(); server.server_close(); thread.join()

    def test_http_approval_forwards_explicit_source_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = PortalJobs(Path(folder)); server = PortalServer(('127.0.0.1', 0), jobs)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                port = server.server_port
                scope = {'entry/src/main/ets/pages/Index.ets': [[3, 3], [717, 726]]}
                with patch.object(jobs, 'approve', return_value={'id': 'r'}) as approve:
                    connection = http.client.HTTPConnection('127.0.0.1', port)
                    connection.request('POST', '/api/runs/r/approve', json.dumps({'reportSha256':'bound', 'sourceRanges':scope}),
                        {'Origin': f'http://127.0.0.1:{port}', 'X-HapTest-Token':jobs.token})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    response.read(); connection.close()
                    approve.assert_called_once_with('r', 'bound', source_ranges=scope)
                    approve.reset_mock()
                    for invalid in (None, {}, [], ''):
                        connection = http.client.HTTPConnection('127.0.0.1', port)
                        connection.request('POST', '/api/runs/r/approve', json.dumps({'reportSha256':'bound', 'sourceRanges':invalid}),
                            {'Origin': f'http://127.0.0.1:{port}', 'X-HapTest-Token':jobs.token})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 400)
                        response.read(); connection.close()
                    approve.assert_not_called()
            finally:
                server.shutdown(); server.server_close(); thread.join()


if __name__ == '__main__': unittest.main()
