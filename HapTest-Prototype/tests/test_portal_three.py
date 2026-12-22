"""Three-device portal fixtures never connect to an emulator or model service."""
from contextlib import contextmanager
import hashlib
import http.client
import importlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from haprepair.pipeline import IGNORED_SOURCE_NAMES, tree_hashes
from haprepair.portal_jobs import PortalError, PortalJobs
from haprepair.testing_portal import PortalServer

MODE = 'three-device-pilot'
ROLES = ('phone', 'tablet', '2in1')
STEPS = ('install-start', 'new-note', 'same-title', 'same-body', 'save-return', 'reopen-observe')


class ThreeDevicePortal(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch('haprepair.portal_jobs.ROOT', self.root).start()
        self.jobs = PortalJobs(self.root / 'state')
        self.project = dict(id='p', name='fixture', supported=True)
        self.jobs.data['projects'].append(self.project)

    def helper(self):
        self.assertIsNotNone(importlib.util.find_spec('haprepair.portal_three'), 'three-device helper is missing')
        return importlib.import_module('haprepair.portal_three')

    def fixture_report(self, run, verdict='passed'):
        output = Path(run['output']) / 'three-device'
        output.mkdir(exist_ok=True)
        source = self.root / 'source'; source.mkdir(exist_ok=True)
        (source / 'page.ets').write_text('source', encoding='utf-8')
        hap = self.root / 'fixture.hap'; hap.write_bytes(b'built-hap')
        expected = dict(title='unique-pilot-note', body='same body')
        actual = dict(expected, body='wrong') if verdict == 'failed' else expected
        devices = {}
        identities = {}
        for index, role in enumerate(ROLES):
            target = f'127.0.0.1:{5555 + index * 2}'
            image = output / role / 'observations/final/native.png'
            image.parent.mkdir(parents=True, exist_ok=True); image.write_bytes(b'actual-fixture-artifact')
            devices[role] = dict(target=target, actions=[{'action':'save','delivered':True}],
                                 final_content=actual, final_screenshot='observations/final/native.png',
                                 screenshots=['observations/final/native.png'])
            identities[role] = dict(target=target, api='21', deviceType=role)
        report = dict(finished_at='done', verdict=verdict, source=str(source),
                      source_hashes=tree_hashes(source, IGNORED_SOURCE_NAMES), hap=str(hap),
                      hap_sha256=hashlib.sha256(hap.read_bytes()).hexdigest(), source_unchanged=True,
                      hap_unchanged=True, frozen_tests_unchanged=True, adapter_unchanged=True, generation_requests=0,
                      fixture=expected, devices=devices, device_identities=identities,
                      steps=[dict(step=name, status='completed',
                                  results={role:dict(status='completed') for role in ROLES}) for name in STEPS],
                      comparison=dict(status=verdict, expected=expected,
                                      actual={role:actual for role in ROLES}, same_across_devices=True))
        (output / 'report.json').write_text(json.dumps(report), encoding='utf-8')
        (output / 'report.html').write_text('<html>actual report</html>', encoding='utf-8')
        (Path(run['output']) / 'three-device-build.json').write_text(json.dumps(
            {key: report[key] for key in ('source', 'source_hashes', 'hap_sha256')}), encoding='utf-8')
        return output, report

    def test_start_selects_new_mode_and_preserves_phone_default(self):
        with patch('haprepair.portal_jobs.threading.Thread') as thread:
            selected = self.jobs.start('p', test_mode=MODE)
            self.assertEqual(selected['testMode'], MODE)
            self.assertIn('创建', selected['scope'])
            self.assertFalse(selected['canApprove'])
            self.jobs.run(selected['id'])['isActive'] = False
            default = self.jobs.start('p')
            self.assertEqual(default['testMode'], 'phone')
            self.assertEqual(thread.call_count, 2)
        with self.assertRaises(PortalError): self.jobs.start('p', test_mode='fake-three')

    def test_discovery_reuses_verified_targets_and_preserves_every_command(self):
        helper = self.helper()
        calls = []
        targets = [f'127.0.0.1:{5555 + index * 2}' for index in range(3)]
        def invoke(argv, **kwargs):
            calls.append(argv)
            value = '\n'.join(targets) if argv[-2:] == ['list', 'targets'] else (
                '21' if argv[-1] == 'const.ohos.apiversion' else ROLES[targets.index(argv[2])])
            return subprocess.CompletedProcess(argv, 0, value.encode(), b'')
        with patch.object(helper.subprocess, 'run', side_effect=invoke), patch.object(helper.subprocess, 'Popen') as launch:
            result = helper.discover_devices(self.root / 'diagnostics')
        self.assertEqual({role:result[role]['target'] for role in ROLES}, dict(zip(ROLES, targets)))
        launch.assert_not_called()
        self.assertEqual(len(list((self.root / 'diagnostics').glob('*.json'))), len(calls) + 1)
        self.assertTrue(all('kill' not in str(argv).lower() and 'uninstall' not in argv for argv in calls))

    def test_planned_targets_ignore_preserved_legacy_phone(self):
        helper = self.helper()
        targets = [f'127.0.0.1:{5555 + i * 2}' for i in range(3)]
        def invoke(argv, **kwargs):
            if argv[-2:] == ['list', 'targets']:
                value = '\n'.join(targets + ['127.0.0.1:15557'])
            else:
                self.assertIn(argv[2], targets)
                value = '21' if argv[-1] == 'const.ohos.apiversion' else ROLES[targets.index(argv[2])]
            return subprocess.CompletedProcess(argv, 0, value.encode(), b'')
        with patch.object(helper.subprocess, 'run', side_effect=invoke):
            found = helper.discover_devices(self.root / 'planned', allowed_targets=set(targets))
        self.assertEqual({row['target'] for row in found.values()}, set(targets))

    def test_missing_duplicate_and_wrong_api_devices_never_fall_back_to_phone(self):
        helper = self.helper()
        for identities in [('phone', 'tablet'), ('phone', 'tablet', 'phone'), ('phone', 'tablet', '2in1')]:
            with self.subTest(identities=identities):
                targets = [f'127.0.0.1:{5555 + index * 2}' for index in range(len(identities))]
                def invoke(argv, **kwargs):
                    value = '\n'.join(targets) if argv[-2:] == ['list', 'targets'] else (
                        '20' if identities == ROLES and argv[-1] == 'const.ohos.apiversion' else
                        '21' if argv[-1] == 'const.ohos.apiversion' else identities[targets.index(argv[2])])
                    return subprocess.CompletedProcess(argv, 0, value.encode(), b'')
                with patch.object(helper.subprocess, 'run', side_effect=invoke):
                    with self.assertRaisesRegex(RuntimeError, '三端|API21|重复'):
                        helper.discover_devices(self.root / ('diagnostics-' + str(len(identities)) + '-'.join(identities)))

    def test_baseline_binds_actual_isolated_source_and_hap(self):
        helper = self.helper()
        source = self.root / 'built'; source.mkdir(); (source / 'page.ets').write_text('code')
        hap = self.root / 'built.hap'; hap.write_bytes(b'actual-build')
        path = self.root / 'baseline.json'
        helper.write_build_baseline(source, hap, path)
        baseline = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(baseline['source'], str(source.resolve()))
        self.assertEqual(baseline['source_hashes'], tree_hashes(source, IGNORED_SOURCE_NAMES))
        self.assertEqual(baseline['hap_sha256'], hashlib.sha256(hap.read_bytes()).hexdigest())

    def test_complete_report_uses_actual_three_paths_and_disables_gpt(self):
        run = self.jobs.new_run(self.project, testMode=MODE)
        output, report = self.fixture_report(run, 'failed')
        self.jobs.finish_native(run, 2)
        actual = self.jobs.public_run(run)
        self.assertEqual(actual['phase'], 'awaiting_review')
        self.assertEqual(actual['verdict'], 'failed')
        self.assertEqual(actual['reportUrl'], f'/artifacts/{run["id"]}/three-device/report.html')
        self.assertEqual(set(actual['threeDevices']), set(ROLES))
        self.assertIn('/three-device/tablet/', actual['threeDevices']['tablet']['screenshotUrl'])
        self.assertEqual(len(actual['checks']), 1)
        self.assertFalse(actual['canApprove']); self.assertFalse(actual['canRetryModel'])
        with self.assertRaisesRegex(PortalError, '三端'):
            self.jobs.approve(run['id'], run['reportSha256'])
        self.assertEqual(self.jobs.artifact(actual['reportUrl']), output / 'report.html')
        with self.assertRaises(PortalError):
            self.jobs.artifact(f'/artifacts/{run["id"]}/three-device/../../state/state.json')

    def test_incomplete_or_changed_report_remains_harness_error(self):
        for mutation in ('missing-image', 'missing-role', 'same-wrong-marked-passed', 'changed-source', 'failed-guard', 'missing-step', 'report-build-mismatch', 'changed-adapter'):
            with self.subTest(mutation=mutation):
                run = self.jobs.new_run(self.project, testMode=MODE)
                output, report = self.fixture_report(run)
                if mutation == 'missing-image': (output / 'phone/observations/final/native.png').unlink()
                elif mutation == 'missing-role': del report['devices']['tablet']
                elif mutation == 'same-wrong-marked-passed': report['devices']['phone']['final_content'] = dict(title='wrong', body='wrong')
                elif mutation == 'changed-source': (Path(report['source']) / 'page.ets').write_text('changed')
                elif mutation == 'failed-guard': report['frozen_tests_unchanged'] = False
                elif mutation == 'missing-step': report['steps'].pop(2)
                elif mutation == 'changed-adapter': report['adapter_unchanged'] = False
                else:
                    path = Path(run['output']) / 'three-device-build.json'
                    baseline = json.loads(path.read_text()); baseline['hap_sha256'] = 'wrong-built-artifact'
                    path.write_text(json.dumps(baseline))
                (output / 'report.json').write_text(json.dumps(report), encoding='utf-8')
                self.jobs.finish_native(run, 0)
                self.assertEqual(run['phase'], 'error')
                self.assertFalse(self.jobs.public_run(run)['canApprove'])

    def test_only_verified_isolated_build_publishes_baseline_before_worker(self):
        self.helper()
        for successful in (False, True):
            with self.subTest(successful=successful):
                uploaded = self.root / ('uploaded-' + str(successful)); uploaded.mkdir()
                profile = uploaded / 'build-profile.json5'
                profile.write_text('{"targetSdkVersion":"6.1.0(24)"}', encoding='utf-8')
                (uploaded / 'page.ets').write_text('uploaded source', encoding='utf-8')
                self.project.update(source=str(uploaded), sourceHashes=tree_hashes(uploaded, IGNORED_SOURCE_NAMES))
                self.jobs.sources = self.root / 'isolated'
                toolchain = self.root / 'out/harmony-app-qualification-20261018/toolchain.json'
                toolchain.parent.mkdir(parents=True, exist_ok=True)
                toolchain.write_text(json.dumps(dict(command=['fixture-build'], session_environment={})))
                run = self.jobs.new_run(self.project, testMode=MODE)
                calls = []
                def invoke(argv, cwd, log, env=None, timeout=300):
                    calls.append(argv)
                    if argv == ['fixture-build']:
                        hap = cwd / 'entry/build/default/outputs/default/entry-default-unsigned.hap'
                        hap.parent.mkdir(parents=True); hap.write_bytes(b'verified-build')
                        log.write_text('BUILD SUCCESSFUL' if successful else 'BUILD FAILED', encoding='utf-8')
                        return 0 if successful else 1
                    self.assertIn('portal_three_job.py', str(argv))
                    baseline = Path(argv[argv.index('--baseline') + 1])
                    built = Path(argv[argv.index('--source') + 1])
                    self.assertNotEqual(built, uploaded)
                    record = json.loads(baseline.read_text(encoding='utf-8'))
                    self.assertEqual(record['source_hashes'], tree_hashes(built, IGNORED_SOURCE_NAMES))
                    self.assertIn('(24)', profile.read_text())
                    self.assertIn('(21)', (built / 'build-profile.json5').read_text())
                    raise RuntimeError('fixture stops before device execution')
                with patch.object(self.jobs, 'command', side_effect=invoke):
                    self.jobs.execute(run['id'])
                self.assertEqual(len(calls), 2 if successful else 1)
                self.assertEqual((Path(run['output']) / 'three-device-build.json').is_file(), successful)
                self.assertFalse(run['isActive'])

    def test_restart_recovers_finished_three_device_worker_without_phone_report(self):
        self.helper()
        run = self.jobs.new_run(self.project, testMode=MODE)
        self.fixture_report(run)
        run.update(phase='interrupted', isActive=False)
        path = Path(run['output']) / 'device-worker.json'
        path.write_text(json.dumps(dict(phase='testing', pid=123, message='barrier running')))
        with patch('haprepair.portal_jobs.worker_alive', return_value=True):
            self.assertTrue(self.jobs.public_run(run)['isActive'])
        path.write_text(json.dumps(dict(phase='finished', returncode=0, finishedAt='done')))
        result = self.jobs.public_run(run)
        self.assertEqual(result['phase'], 'awaiting_review')
        self.assertIn('/three-device/report.html', result['reportUrl'])
        self.assertFalse(result['canApprove'])

    def test_supervisor_holds_shared_lease_during_discovery_and_driver(self):
        self.helper()
        self.assertIsNotNone(importlib.util.find_spec('scripts.portal_three_job'), 'three-device supervisor is missing')
        worker = importlib.import_module('scripts.portal_three_job')
        run = self.jobs.new_run(self.project, testMode=MODE)
        output, report = self.fixture_report(run)
        # The real driver requires a fresh three-device output.
        baseline = Path(run['output']) / 'three-device-build.json'
        baseline.write_text(json.dumps({key:report[key] for key in ('source','source_hashes','hap_sha256')}))
        for image in output.rglob('*'):
            if image.is_file(): image.unlink()
        for directory in sorted((p for p in output.rglob('*') if p.is_dir()), reverse=True): directory.rmdir()
        output.rmdir()
        entered = []
        @contextmanager
        def lease():
            entered.append(True)
            try: yield
            finally: entered.pop()
        def discovery(path):
            self.assertTrue(entered)
            return report['device_identities']
        def execute(argv, directory, record):
            self.assertTrue(entered)
            self.assertIn('--baseline', argv)
            self.assertNotIn('--reset-owned-app', argv)
            self.fixture_report(run)
            return 0
        with patch.object(worker, 'ROOT', self.root), patch.object(worker, 'device_lease', lease), \
                patch.object(worker, 'ensure_devices', side_effect=discovery), \
                patch.object(worker, 'supervise_native', side_effect=execute):
            self.assertEqual(worker.supervise(Path(report['source']), Path(report['hap']), baseline, Path(run['output'])), 0)
        self.assertEqual(entered, [])
        self.assertEqual(json.loads((Path(run['output']) / 'device-worker.json').read_text())['phase'], 'finished')

    def test_http_forwards_explicit_mode_and_legacy_missing_mode(self):
        server = PortalServer(('127.0.0.1', 0), self.jobs)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            port = server.server_port
            with patch.object(self.jobs, 'start', return_value={'id':'fixture'}) as start:
                for payload in (dict(projectId='p', testMode=MODE), dict(projectId='p'),
                                dict(projectId='p',testMode='three-device-consistency',executionMode='sequential')):
                    connection = http.client.HTTPConnection('127.0.0.1', port)
                    connection.request('POST', '/api/runs', json.dumps(payload),
                                       {'Origin':f'http://127.0.0.1:{port}', 'X-HapTest-Token':self.jobs.token})
                    response = connection.getresponse(); response.read(); connection.close()
                    self.assertEqual(response.status, 201)
                self.assertEqual(start.call_args_list[0].kwargs, {'test_mode':MODE})
                self.assertEqual(start.call_args_list[1].kwargs, {'test_mode':'phone'})
                self.assertEqual(start.call_args_list[2].kwargs, {'test_mode':'three-device-consistency','execution_mode':'sequential'})
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)

    def test_web_exposes_bounded_mode_and_three_actual_image_columns(self):
        root = Path(__file__).resolve().parents[1] / 'web/testing-portal'
        html = (root / 'index.html').read_text(encoding='utf-8')
        script = (root / 'app.js').read_text(encoding='utf-8')
        self.assertIn('id="test-mode"', html)
        self.assertIn('value="three-device-pilot"', html)
        self.assertIn('id="three-device-grid"', html)
        self.assertIn('testMode:', script)
        self.assertIn('threeDevices', script)


if __name__ == '__main__':
    unittest.main()
