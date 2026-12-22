"""Generated native checkpoints, app scoping and frozen-plan safety."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile
import copy
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]


class DynamicRunnerContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / 'scripts/consistency_dynamic.py'
        if path.is_file():
            spec = importlib.util.spec_from_file_location('dynamic_runner', path)
            cls.driver = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.driver)
        else:
            cls.driver = None

    def setUp(self):
        self.assertIsNotNone(self.driver, 'Dynamic runner missing')

    def test_app_scope_excludes_background_ime_and_other_apps(self):
        raw = {'children': [
            {'attributes': {'bundleName': 'org.sample.weather', 'focused': 'true'}},
            {'attributes': {'bundleName': 'com.huawei.hmos.inputmethod', 'focused': 'false'}}]}
        ev = {'nodes': [{'path': 'root/0/0', 'key': 'city', 'text': 'Sunny'},
                        {'path': 'root/1/0', 'key': 'consent', 'text': '同意'}]}
        result = self.driver.scope_application(raw, ev, 'org.sample.weather')
        self.assertEqual([n['key'] for n in result['nodes']], ['city'])
        self.assertTrue(result['window_focused'])
        self.assertEqual(self.driver.scope_application(raw, ev, 'org.other.app')['nodes'], [])

    def test_foreground_requires_actual_bundle_module_ability(self):
        app = dict(bundle='org.sample.weather', module='weather', ability='Main')
        good = 'Mission ID #1\n [org.sample.weather:weather:Main]\n state #FOREGROUND\n'
        self.assertTrue(self.driver.foreground_verified(good, app))
        self.assertFalse(self.driver.foreground_verified(good.replace(':Main]', ':Other]'), app))
        self.assertFalse(self.driver.foreground_verified(good.replace('#FOREGROUND', '#BACKGROUND'), app))

    def test_ids_ambiguous_only_outside_application_are_recovered_after_scope(self):
        raw = {'children': [{'attributes': {'bundleName': 'org.sample.weather', 'focused': 'true'}},
                            {'attributes': {'bundleName': 'org.other.app'}}]}
        ev = {'nodes': [{'path': 'root/0/0', 'key': 'settings@root/0/0', 'match': 'ambiguous-id'},
                        {'path': 'root/1/0', 'key': 'settings@root/1/0', 'match': 'ambiguous-id'}]}
        node = self.driver.scope_application(raw, ev, 'org.sample.weather')['nodes'][0]
        self.assertEqual((node['key'], node['match']), ('settings', 'id'))

    def test_empty_or_partial_evidence_cannot_create_passing_summary(self):
        self.assertEqual(self.driver.summary_verdict([]), 'error')
        self.assertEqual(self.driver.summary_verdict([{'status': 'passed'}, {'status': 'error'}]), 'error')
        self.assertEqual(self.driver.summary_verdict([{'status': 'failed'}]), 'failed')
        self.assertEqual(self.driver.summary_verdict([{'status': 'passed'}]), 'passed')

    def test_frozen_case_set_change_cannot_silently_pass(self):
        point = {'check_ids': ['first', 'second']}
        checks = [{'id': 'first', 'status': 'passed'}]
        self.driver.enforce_frozen_checks(point, checks, 'page')
        self.assertTrue(any(row['status'] == 'error' for row in checks))

    def test_after_navigation_waits_for_stable_observations(self):
        app = self.driver.NativeApp.__new__(self.driver.NativeApp)
        def evidence(text):
            return {'foreground_verified': True, 'screenshot': 'native.png', 'evidence': 'evidence.json',
                    'nodes': [{'key': 'page', 'match': 'id', 'type': 'Text', 'text': text}]}
        app.capture = Mock(side_effect=[evidence('Loading'), evidence('Destination'), evidence('Destination')])
        actual = app.stabilize('after-tap')
        self.assertEqual(actual['nodes'][0]['text'], 'Destination')
        self.assertEqual(app.capture.call_count, 3)

    def test_missing_frame_interrupts_consecutive_stable_observations(self):
        app = self.driver.NativeApp.__new__(self.driver.NativeApp)
        def evidence(text):
            return {'foreground_verified': True, 'screenshot': 'native.png', 'evidence': 'evidence.json',
                    'nodes': [{'key': 'page', 'match': 'id', 'type': 'Text', 'text': text}]}
        app.capture = Mock(side_effect=[evidence('A'), ValueError('No fresh Harmony native hierarchy'),
                                       evidence('A'), evidence('B'), evidence('B')])
        with patch.object(self.driver.time, 'sleep'):
            actual = app.stabilize('launch')
        self.assertEqual(actual['nodes'][0]['text'], 'B')
        self.assertEqual(app.capture.call_count, 5)

    def test_cold_boot_waits_for_layout_then_swipes_only_observed_system_lock(self):
        with tempfile.TemporaryDirectory() as temp:
            app = self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder = Path(temp); app.device = Mock(); app.command = Mock(return_value='No Error')
            app.result = {'actions':[]}
            lock = dict(viewport={'width':1000,'height':2000},nodes=[dict(key='ScreenLockRootComponent',path='root/0/0',
                rect={'x':0,'y':0,'width':1000,'height':2000},visible=True,enabled=True)])
            calls = []
            def snapshot(folder):
                calls.append(folder)
                if len(calls) == 1: raise ValueError('No fresh Harmony native hierarchy')
                folder.mkdir(parents=True)
                raw = {'children':[{'attributes':{'bundleName':'com.ohos.sceneboard','focused':'true'}}]}
                (folder/'native.json').write_text(json.dumps(raw),encoding='utf-8')
                return lock if len(calls) == 2 else dict(viewport=lock['viewport'],nodes=[])
            app.device.snapshot.side_effect = snapshot
            with patch.object(self.driver.time,'sleep'):
                app.prepare_screen()
            app.command.assert_any_call('shell','uitest','uiInput','swipe','500','1600','500','400')
            self.assertEqual(app.result['actions'][0]['action'],'system-unlock-gesture')

    def test_status_bar_only_during_tablet_boot_is_not_a_ready_system_screen(self):
        with tempfile.TemporaryDirectory() as temp:
            app=self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder=Path(temp);app.device=Mock();app.command=Mock(return_value='No Error')
            app.result={'actions':[]};attempts=[]
            def snapshot(folder):
                folder.mkdir(parents=True);attempts.append(folder)
                window={'bundleName':'','focused':'false'} if len(attempts) in (1,3) else {
                    'bundleName':'com.ohos.sceneboard','focused':'true'}
                (folder/'native.json').write_text(json.dumps({'children':[{'attributes':window}]}),encoding='utf-8')
                nodes=[dict(key='ScreenLockRootComponent',path='root/0/0',
                            rect={'x':0,'y':0,'width':2560,'height':1600},visible=True,enabled=True)] if len(attempts) in (2,4) else []
                return dict(viewport={'width':2560,'height':130 if len(attempts)==1 else 1600},nodes=nodes)
            app.device.snapshot.side_effect=snapshot
            with patch.object(self.driver.time,'sleep'):
                app.prepare_screen()
            self.assertEqual(len(attempts),5)
            self.assertEqual([a['action'] for a in app.result['actions']],['system-unlock-gesture'])

    def test_ambiguous_focused_windows_cannot_count_as_ready(self):
        with tempfile.TemporaryDirectory() as temp:
            app=self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder=Path(temp);app.device=Mock();app.command=Mock();app.result={'actions':[]}
            attempts=[]
            def snapshot(folder):
                folder.mkdir(parents=True);attempts.append(folder)
                windows=[{'attributes':{'bundleName':'org.example.app','focused':'true'}}]
                if len(attempts)==1:windows.append({'attributes':{'bundleName':'com.ohos.sceneboard','focused':'true'}})
                (folder/'native.json').write_text(json.dumps({'children':windows}),encoding='utf-8')
                return {'nodes':[]}
            app.device.snapshot.side_effect=snapshot
            with patch.object(self.driver.time,'sleep'):
                app.prepare_screen()
            self.assertEqual(len(attempts),2)
            self.assertEqual(app.result['actions'],[])

    def test_missing_focused_window_times_out_without_unlock_gesture(self):
        with tempfile.TemporaryDirectory() as temp:
            app=self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder=Path(temp);app.device=Mock();app.command=Mock();app.result={'actions':[]}
            def snapshot(folder):
                folder.mkdir(parents=True)
                (folder/'native.json').write_text('{"children":[]}',encoding='utf-8')
                return {'nodes':[]}
            app.device.snapshot.side_effect=snapshot
            with patch.object(self.driver.time,'monotonic',side_effect=[0,181]):
                with self.assertRaisesRegex(RuntimeError,'前台窗口'):app.prepare_screen()
            self.assertEqual(app.result['actions'],[])
            self.assertFalse(any(call.args[:4]==('shell','uitest','uiInput','swipe') for call in app.command.call_args_list))

    def test_similar_application_node_does_not_trigger_system_unlock(self):
        with tempfile.TemporaryDirectory() as temp:
            app = self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder=Path(temp); app.device=Mock(); app.command=Mock();app.result={'actions':[]}
            def snapshot(folder):
                folder.mkdir(parents=True)
                (folder/'native.json').write_text(json.dumps({'children':[{'attributes':{'bundleName':'org.example.app','focused':'true'}}]}),encoding='utf-8')
                return {'nodes':[{'key':'ScreenLockRootComponent','path':'root/0/0'}]}
            app.device.snapshot.side_effect=snapshot
            app.prepare_screen()
            self.assertFalse(any(call.args[:4] == ('shell','uitest','uiInput','swipe') for call in app.command.call_args_list))

    def test_background_app_lock_name_cannot_trigger_system_gesture(self):
        with tempfile.TemporaryDirectory() as temp:
            app = self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder=Path(temp); app.device=Mock(); app.command=Mock();app.result={'actions':[]}
            def snapshot(folder):
                folder.mkdir(parents=True)
                raw={'children':[{'attributes':{'bundleName':'com.ohos.sceneboard','focused':'true'}},
                                 {'attributes':{'bundleName':'org.example.app','focused':'false'}}]}
                (folder/'native.json').write_text(json.dumps(raw),encoding='utf-8')
                return dict(viewport={'width':1000,'height':2000},nodes=[dict(key='ScreenLockRootComponent',
                    path='root/1/0',rect={'x':0,'y':0,'width':1000,'height':2000},visible=True,enabled=True)])
            app.device.snapshot.side_effect=snapshot
            app.prepare_screen()
            self.assertFalse(any(call.args[:4] == ('shell','uitest','uiInput','swipe') for call in app.command.call_args_list))

    def test_empty_zero_viewport_during_pc_boot_is_waited_without_inventing_layout(self):
        with tempfile.TemporaryDirectory() as temp:
            app=self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder=Path(temp);app.device=Mock();app.command=Mock();app.result={'actions':[]}
            attempts=[]
            def snapshot(folder):
                folder.mkdir(parents=True);attempts.append(folder)
                raw=({'attributes':{'bounds':'[0,0][0,0]'},'children':[]} if len(attempts)==1 else
                     {'attributes':{'bounds':'[0,0][3120,2080]'},'children':[{'attributes':{
                         'bundleName':'com.ohos.sceneboard','focused':'true'}}]})
                (folder/'native.json').write_text(json.dumps(raw),encoding='utf-8')
                if len(attempts)==1: raise ValueError('Invalid viewport')
                return {'nodes':[],'viewport':{'width':3120,'height':2080}}
            app.device.snapshot.side_effect=snapshot
            with patch.object(self.driver.time,'sleep'):
                app.prepare_screen()
            self.assertEqual(len(attempts),2)
            self.assertEqual(json.loads((attempts[0]/'native.json').read_text())['attributes']['bounds'],'[0,0][0,0]')
            self.assertEqual(app.result['actions'],[])

    def test_invalid_nonempty_layout_is_not_treated_as_transient_empty_boot(self):
        with tempfile.TemporaryDirectory() as temp:
            app=self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder=Path(temp);app.device=Mock();app.command=Mock();app.result={'actions':[]}
            def snapshot(folder):
                folder.mkdir(parents=True)
                (folder/'native.json').write_text(json.dumps({'attributes':{'bounds':'[0,0][0,0]'},'children':[{}]}),encoding='utf-8')
                raise ValueError('Invalid viewport')
            app.device.snapshot.side_effect=snapshot
            with self.assertRaisesRegex(ValueError,'Invalid viewport'):app.prepare_screen()

    def test_post_launch_empty_layout_is_retried_until_two_real_app_observations(self):
        from haprepair.evidence import import_haptest
        with tempfile.TemporaryDirectory() as temp:
            app=self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.output=Path(temp);app.folder=app.output/'pc';app.folder.mkdir()
            app.count=0;app.role='2in1';app.target='127.0.0.1:15555'
            app.application=dict(bundle='org.example.app',module='entry',ability='Main')
            app.result={'screenshots':[]};app.device=Mock()
            app.command=Mock(return_value='Mission ID #1\n [org.example.app:entry:Main]\n state #FOREGROUND\n')
            snapshots=[]
            def snapshot(folder):
                snapshots.append(folder);folder.mkdir(parents=True)
                raw=({'attributes':{'bounds':'[0,0][0,0]'},'children':[]} if len(snapshots)==1 else
                     {'attributes':{'bounds':'[0,0][200,300]'},'children':[{'attributes':{
                         'bounds':'[0,0][200,300]','bundleName':'org.example.app','focused':'true'},
                         'children':[{'attributes':{'bounds':'[0,0][100,30]','id':'title','type':'Text',
                             'text':'Ready','visible':'true','enabled':'true'}}]}]})
                (folder/'native.json').write_text(json.dumps(raw),encoding='utf-8')
                return import_haptest(raw,'fixture')
            app.device.snapshot.side_effect=snapshot
            with patch.object(self.driver.time,'sleep'):
                result=app.stabilize('launch')
            self.assertTrue(result['foreground_verified'])
            self.assertEqual(len(snapshots),3)
            self.assertEqual(len(app.result['screenshots']),2)
            self.assertEqual(json.loads((snapshots[0]/'native.json').read_text())['children'],[])

    def test_ime_first_use_blocker_preserves_evidence_and_reports_device_preparation(self):
        from haprepair.evidence import import_haptest
        with tempfile.TemporaryDirectory() as temp:
            app=self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.output=Path(temp);app.folder=app.output/'pc';app.folder.mkdir()
            app.count=0;app.role='2in1';app.target='127.0.0.1:15555'
            app.application=dict(bundle='org.example.app',module='entry',ability='Main')
            app.result={'screenshots':[]};app.device=Mock();app.command=Mock(return_value='')
            raw={'attributes':{'bounds':'[0,0][200,300]'},'children':[{'attributes':{
                'bundleName':'com.huawei.hmos.inputmethod','focused':'true','visible':'true','bounds':'[0,0][200,300]'},'children':[
                {'attributes':dict(type=kind,id=key,text=text,clickable=clickable,visible='true',bounds='[0,0][100,30]')}
                for kind,key,text,clickable in [('Text','','小艺输入法','false'),
                    ('Text','','本应用需要联网，详情请参阅隐私声明。','false'),
                    ('Button','Paf.Permission.button_cancel','取消','true'),
                    ('Button','Paf.Permission.button_confirm','同意','true')]]}]}
            def snapshot(folder):
                folder.mkdir(parents=True);(folder/'native.json').write_text(json.dumps(raw),encoding='utf-8')
                return import_haptest(raw,'fixture')
            app.device.snapshot.side_effect=snapshot
            app.device.screen.side_effect=lambda folder:(folder/'native.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture')
            with self.assertRaisesRegex(RuntimeError,'设备初始化未完成.*电脑'):
                app.capture('launch')
            self.assertEqual(app.count,1)
            folder=app.folder/'observations/0001-launch'
            self.assertTrue((folder/'native.png').is_file())
            self.assertFalse(json.loads((folder/'evidence.json').read_text(encoding='utf-8'))['foreground_verified'])
            self.assertFalse(any(call.args[:3]==('shell','uitest','uiInput') for call in app.command.call_args_list))

    def test_each_launch_prepares_cold_guest_and_repeated_ui_folders_are_unique(self):
        app = self.driver.NativeApp.__new__(self.driver.NativeApp)
        app.prepare_screen=Mock(); app.command=Mock(return_value='start ability successfully')
        app.stabilize=Mock(return_value={});app.application=dict(bundle='example',ability='Main',module='entry')
        app.launch()
        app.prepare_screen.assert_called_once()
        with tempfile.TemporaryDirectory() as temp:
            app = self.driver.NativeApp.__new__(self.driver.NativeApp)
            app.folder=Path(temp); app.device=Mock();app.command=Mock();app.result={'actions':[]}
            def snapshot(folder):
                folder.mkdir(parents=True)
                (folder/'native.json').write_text(json.dumps({'children':[{'attributes':{
                    'bundleName':'org.example.app','focused':'true'}}]}),encoding='utf-8')
                return {'nodes':[]}
            app.device.snapshot.side_effect=snapshot
            app.prepare_screen(); app.prepare_screen()
            folders=[call.args[0] for call in app.device.snapshot.call_args_list]
            self.assertEqual(len(folders),len(set(folders)))

    def test_missing_raw_boolean_is_unknown_after_frozen_normalization(self):
        from haprepair.evidence import import_haptest
        raw = {'attributes': {'bounds': '[0,0][200,300]'}, 'children': [
            {'attributes': {'bundleName': 'org.sample.weather', 'focused': 'true', 'bounds': '[0,0][200,300]'},
             'children': [{'attributes': {'id': 'weather', 'type': 'Button', 'text': 'Details',
                                         'clickable': 'true', 'visible': 'true', 'bounds': '[0,0][100,50]'}, 'children': []}]}]}
        ev = self.driver.scope_application(raw, import_haptest(raw, 'fixture'), 'org.sample.weather')
        button = next(n for n in ev['nodes'] if n['key'] == 'weather')
        self.assertIsNone(button.get('enabled'))
        ev.update(foreground_verified=True, evidence='evidence.json', screenshot='native.png')
        checks = self.driver.compare_checkpoint('Weather', {role:ev for role in self.driver.ROLES})
        self.assertTrue(any(c['kind']=='state' and c['status']=='error' for c in checks))

    def test_generic_discovery_and_frozen_navigation_run_without_business_tasks(self):
        self.check_generic('parallel')

    def test_sequential_real_driver_binds_lifecycle_and_keeps_replay_mode(self):
        self.check_generic('sequential')

    def check_generic(self, mode):
        driver = self.driver
        with tempfile.TemporaryDirectory(prefix='dynamic-fixture-', dir=ROOT / 'out') as temporary:
            base = Path(temporary); source = base / 'source'; source.mkdir()
            def write(path, value):
                p = source / path; p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(value), encoding='utf-8')
            metadata = dict(name='weather', type='entry', mainElement='WeatherMain',
                deviceTypes=['phone', 'tablet', '2in1'], pages='$profile:pages',
                abilities=[dict(name='WeatherMain', exported=True, skills=[dict(
                    entities=['entity.system.home'], actions=['ohos.want.action.home'])])])
            write('AppScope/app.json5', {'app': {'bundleName': 'org.sample.weather'}})
            write('build-profile.json5', {'modules': [{'name': 'weather', 'srcPath': './weather'}]})
            write('weather/src/main/module.json5', {'module': metadata})
            write('weather/src/main/resources/base/profile/pages.json', {'src': ['pages/Weather', 'pages/About']})
            hap = base / 'weather.hap'
            with zipfile.ZipFile(hap, 'w') as archive:
                archive.writestr('module.json', json.dumps({'app': {'bundleName': 'org.sample.weather'}, 'module': metadata}))
            baseline = base / 'baseline.json'
            driver.write_json(baseline, {'source': str(source.resolve()),
                'source_hashes': driver.tree_hashes(source, driver.IGNORED_SOURCE_NAMES), 'hap_sha256': driver.sha(hap)})

            class FakeApp:
                def __init__(self, role, target, application, output):
                    self.role, self.target, self.output, self.state, self.count = role, target, output, 'entry', 0
                    self.result = dict(target=target, role=role, actions=[], screenshots=[], verdict='running')
                def command(self, *args):
                    return '21' if args[-1] == 'const.ohos.apiversion' else self.role
                def capture(self, label):
                    self.count += 1
                    folder = self.output / self.role / str(self.count); folder.mkdir(parents=True)
                    (folder / 'native.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture')
                    text = 'Sunny' if self.state == 'entry' else 'Weather 1.0'
                    raw={'attributes':{'bounds':'[0,0][200,300]'},'children':[{'attributes':{
                        'bounds':'[0,0][200,300]','bundleName':'org.sample.weather','focused':'true'},'children':[
                        {'attributes':dict(id=key,type=kind,text=value,clickable=clickable,
                            bounds='[0,0][100,30]',enabled='true',visible='true')} for key,kind,value,clickable in (
                            ('content','Text',text,'false'),('navigation','Button','About' if self.state=='entry' else 'Back','true'))]}]}
                    (folder/'native.json').write_text(json.dumps(raw),encoding='utf-8')
                    from haprepair.evidence import import_haptest
                    ev=driver.scope_application(raw,import_haptest(raw,'fixture'),'org.sample.weather')
                    ev.update(foreground_verified=True, bundle='org.sample.weather', role=self.role, target=self.target,
                              evidence=(folder / 'evidence.json').relative_to(self.output).as_posix(),
                              screenshot=(folder / 'native.png').relative_to(self.output).as_posix())
                    driver.write_json(folder / 'evidence.json', ev)
                    self.result['screenshots'].append(ev['screenshot']); self.result['final_screenshot'] = ev['screenshot']
                    return ev
                def install(self, path):
                    self.result['actions'].append({'action': 'install'})
                    return self.capture('install')
                def launch(self, restart=False):
                    self.state = 'entry'
                    return self.capture('launch')
                def tap(self, selector, label):
                    self.state = 'about'; self.result['actions'].append({'action': 'tap', 'label': label})
                    return self.capture('tap')

            targets = {role: f'127.0.0.1:{5555 + i * 2}' for i, role in enumerate(driver.ROLES)}
            active = []
            @contextmanager
            def fixture_session(role, output):
                self.assertEqual(active,[])
                active.append(role)
                output.mkdir(parents=True)
                pid = driver.ROLES.index(role) + 100
                driver.write_json(output/'startup.json',dict(startedAt=driver.timestamp(),ready=True,
                    devices={role:dict(pid=pid,reused=False)}))
                try:
                    yield dict(target=targets[role])
                finally:
                    driver.write_json(output/'closed.json',dict(role=role,pid=pid,closed=True,finishedAt=driver.timestamp()))
                    active.clear()
            with patch.object(driver, 'NativeApp', FakeApp), patch('haprepair.portal_sequential.single_device', fixture_session):
                first = driver.run(source, hap, baseline, base / 'first', targets, max_points=2, max_depth=1, execution_mode=mode)
                self.assertEqual(first['verdict'], 'passed')
                self.assertEqual([p['label'] for p in first['checkpoints']], ['应用初始界面', 'About'])
                from haprepair.portal_consistency import validate_complete_report
                driver.shutil.copyfile(baseline,base/'consistency-build.json')
                validate_complete_report(first,base/'first',0)
                if mode == 'sequential':
                    self.assertEqual(len(first['collection']['sessions']),6)
                    self.assertEqual(active,[])
                    with self.assertRaisesRegex(ValueError,'execution mode'):
                        driver.run(source,hap,baseline,base/'wrong-mode',targets,
                                   plan_path=base/'first/plan.json',execution_mode='parallel')
                    forged=copy.deepcopy(first);forged['collection']['sessions'].pop()
                    with self.assertRaisesRegex(ValueError,'生命周期'):
                        validate_complete_report(forged,base/'first',0)
                    receipt=first['collection']['sessions'][0]
                    closed=base/'first'/receipt;original_bytes=closed.read_bytes()
                    data=json.loads(original_bytes);data['closed']=False;driver.write_json(closed,data)
                    forged=copy.deepcopy(first);forged['evidence_hashes'][receipt]=driver.sha(closed)
                    with self.assertRaisesRegex(ValueError,'关闭'):
                        validate_complete_report(forged,base/'first',0)
                    closed.write_bytes(original_bytes)
                candidate = base / 'candidate'; driver.shutil.copytree(source, candidate)
                (candidate / 'page.ets').write_text('isolated repair fixture', encoding='utf-8')
                next_baseline = base / 'candidate-build.json'
                driver.write_json(next_baseline, {'source': str(candidate.resolve()),
                    'source_hashes': driver.tree_hashes(candidate, driver.IGNORED_SOURCE_NAMES), 'hap_sha256': driver.sha(hap)})
                frozen = driver.run(candidate, hap, next_baseline, base / 'replay', targets,
                                    plan_path=base / 'first/plan.json', max_points=2, max_depth=1, execution_mode=mode)
            self.assertEqual(frozen['verdict'], 'passed')
            self.assertEqual(frozen['plan_sha256'], first['plan_sha256'])
            self.assertEqual([c['id'] for c in frozen['checks']], [c['id'] for c in first['checks']])
            self.assertNotEqual(frozen['source_hashes'], first['source_hashes'])
            self.assertEqual(frozen['replay_origin']['source_hashes'], first['source_hashes'])
            self.assertNotIn('title', frozen)


if __name__ == '__main__':
    unittest.main()
