import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import struct
from types import SimpleNamespace

from haprepair.devices import import_android, select_node, native_action, run_command, capture_device, doctor
from haprepair.crossplatform import compare_platforms

XML = '<hierarchy rotation="0"><node resource-id="app:id/save" text="Save" class="Button" clickable="true" enabled="true" bounds="[10,20][100,60]" /></hierarchy>'


class DeviceTests(unittest.TestCase):
    def test_outermost_webview_selector_ignores_nested_accessibility_document(self):
        xml='<hierarchy><node class="android.webkit.WebView" bounds="[0,132][752,1536]"><node class="android.webkit.WebView" text="Document" bounds="[0,132][752,1536]" /></node></hierarchy>'
        evidence=import_android(xml,'nested',752,1632)
        with self.assertRaisesRegex(ValueError,'found 2'):
            select_node(evidence,{'type':'android.webkit.WebView'})
        self.assertEqual(select_node(evidence,{'type':'android.webkit.WebView','scope':'outermost'})['key'],'root/0')

    def test_outermost_webview_selector_still_rejects_separate_hosts(self):
        xml='<hierarchy><node class="android.webkit.WebView" bounds="[0,0][100,100]" /><node class="android.webkit.WebView" bounds="[0,100][100,200]" /></hierarchy>'
        evidence=import_android(xml,'separate',100,200)
        with self.assertRaisesRegex(ValueError,'found 2'):
            select_node(evidence,{'type':'android.webkit.WebView','scope':'outermost'})

    def test_android_native_validation_uses_device_png_and_android_tap(self):
        from contextlib import contextmanager
        from io import BytesIO
        from PIL import Image
        @contextmanager
        def forwarded(*args): yield 'http://127.0.0.1:9222'
        xml='<hierarchy rotation="0"><node class="android.webkit.WebView" bounds="[0,50][390,800]" /></hierarchy>'
        stream=BytesIO(); Image.new('RGB',(390,844),'white').save(stream,format='PNG')
        calls=[]
        def command(argv,*args):
            calls.append(argv)
            if 'cat' in argv: return xml.encode()
            if 'screencap' in argv: return stream.getvalue()
            return b''
        def attached(*args,**kwargs):
            self.assertEqual(kwargs['native_frame'],{'x':0,'y':50,'width':390,'height':750})
            kwargs['native_tap'](100,200)
            return {'checks':[],'warnings':[],'capabilities':['geometry','text','text-metrics','hit-test'],
                    'native_input_validation':{'status':'failed'}}
        config={'platform':'android','target':'fixture','system_screenshot':True,'native_validation':True,
                'checks':[],'webview':{'socket':'webview_devtools_remote_123','page_url':'http://app'}}
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.devices.run_command',side_effect=command), \
             patch('haprepair.cdp.forwarded_endpoint',side_effect=forwarded), \
             patch('haprepair.cdp.capture_cdp',side_effect=attached), \
             patch('haprepair.native_visual.validate_native_visual',return_value={'status':'passed'}):
            root=Path(folder)/'capture'; ev=capture_device(config,root,'meal','fixture')
            self.assertEqual((root/ev['native_system_screenshot']).read_bytes(),stream.getvalue())
            self.assertTrue(any(call[1:]==['-s','fixture','shell','input','tap','100','200'] for call in calls))
            self.assertFalse(next(c['passed'] for c in ev['checks'] if c['action']=='assert_native_center_delivery'))
            self.assertNotIn('native-overlay-occlusion',ev['unverified_checks'])

    def test_initial_readiness_polls_missing_control_then_taps_once(self):
        native=import_android(XML,'meal',390,844)
        empty=copy.deepcopy(native);empty['nodes']=[]
        config={'platform':'harmony','target':'fixture','settle_seconds':0,
                'initial_ready_timeout_seconds':3,
                'actions':[{'action':'tap','selector':{'text':'Save'}}],'checks':[]}
        with tempfile.TemporaryDirectory() as folder, \
             patch('haprepair.devices.capture_haptest',side_effect=[empty,native,native]) as snapshots, \
             patch('haprepair.devices.run_command',return_value=b'') as commands, \
             patch('haprepair.devices.time.sleep'):
            root=Path(folder)/'capture'
            result=capture_device(config,root,'meal','fixture')
            self.assertEqual(len(result['nodes']),1)
            self.assertEqual(snapshots.call_count,3)
            self.assertEqual(commands.call_count,1)
            self.assertIn('click',commands.call_args.args[0])
            self.assertEqual(snapshots.call_args_list[1].args[1],root/'readiness-000')

    def test_initial_readiness_does_not_retry_ambiguous_control(self):
        native=import_android(XML,'meal',390,844)
        native['nodes'].append(copy.deepcopy(native['nodes'][0]))
        config={'platform':'harmony','target':'fixture','initial_ready_timeout_seconds':3,
                'actions':[{'action':'tap','selector':{'text':'Save'}}],'checks':[]}
        with tempfile.TemporaryDirectory() as folder, \
             patch('haprepair.devices.capture_haptest',return_value=native) as snapshots, \
             patch('haprepair.devices.run_command') as commands:
            with self.assertRaisesRegex(ValueError,'found 2'):
                capture_device(config,Path(folder)/'capture','meal','fixture')
            self.assertEqual(snapshots.call_count,1)
            commands.assert_not_called()

    def test_initial_readiness_timeout_records_failure_without_tap(self):
        native=import_android(XML,'meal',390,844);native['nodes']=[]
        config={'platform':'harmony','target':'fixture','initial_ready_timeout_seconds':1,
                'actions':[{'action':'tap','selector':{'text':'Save'}}],'checks':[]}
        with tempfile.TemporaryDirectory() as folder, \
             patch('haprepair.devices.capture_haptest',return_value=native), \
             patch('haprepair.devices.run_command') as commands, \
             patch('haprepair.devices.time.monotonic',side_effect=[0,2]):
            root=Path(folder)/'capture'
            with self.assertRaisesRegex(TimeoutError,'Initial native control'):
                capture_device(config,root,'meal','fixture')
            commands.assert_not_called()
            failure=__import__('json').loads((root/'capture-failed.json').read_text())
            self.assertEqual(failure['stage'],'native-readiness')
            self.assertFalse((root/'evidence.json').exists())

    def test_native_swipe_stays_in_measured_visible_bounds(self):
        evidence=import_android(XML,'meal',390,844)
        evidence['nodes'][0]['rect']={'x':0,'y':0,'width':390,'height':844}
        step={'action':'swipe_up','selector':{'key':'app:id/save'}}
        self.assertEqual(native_action('harmony',step,evidence),
                         ['shell','uitest','uiInput','swipe','195','675','195','169'])
        evidence['nodes'][0]['rect']['height']=40
        with self.assertRaises(ValueError):native_action('harmony',step,evidence)

    def test_doctor_requires_harmony_only_by_default(self):
        def listed(argv, **kwargs):
            output = b'List of devices attached\n\n' if argv[0] == 'adb' else b'127.0.0.1:5555\n'
            return SimpleNamespace(returncode=0, stdout=output)
        with patch('haprepair.devices.resolve_tool', side_effect=lambda name: name), \
             patch('haprepair.devices.subprocess.run', side_effect=listed):
            self.assertTrue(doctor('adb', 'hdc')['ready'])
            self.assertFalse(doctor('adb', 'hdc', 'both')['ready'])

    def test_zero_exit_native_error_rejects_capture(self):
        config={'platform':'android','target':'fixture','checks':[]}
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.devices.run_command',return_value=b'ERROR: UI hierarchy unavailable'):
            with self.assertRaises(RuntimeError):
                capture_device(config,Path(folder)/'capture','meal','fixture')
            self.assertFalse((Path(folder)/'capture/evidence.json').exists())

    def test_device_webview_does_not_claim_native_overlay_validation(self):
        from contextlib import contextmanager
        from haprepair.analysis import analyze
        @contextmanager
        def forwarded(*args): yield 'http://127.0.0.1:9222'
        native=import_android(XML,'meal',390,844)
        native['producer']='haptest-viewer'
        dom=copy.deepcopy(native)
        dom['checks']=[{'action':'assert_text','passed':True}]
        dom['capabilities']=['geometry','text','text-metrics','hit-test']
        config={'platform':'harmony','target':'fixture','checks':[],
                'webview':{'socket':'webview_devtools_remote_123','page_url':'http://app'}}
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.devices.capture_haptest',return_value=native), \
             patch('haprepair.cdp.forwarded_endpoint',side_effect=forwarded), patch('haprepair.cdp.capture_cdp',return_value=dom):
            ev=capture_device(config,Path(folder)/'capture','meal','fixture')
            self.assertIn('native-overlay-occlusion',analyze(ev)['unsupported'])
            self.assertEqual(ev['producer'],'harmony-webview-cdp')
            self.assertTrue((Path(folder)/'capture/native-evidence.json').exists())

    def test_completed_native_delivery_failure_is_a_failed_gate_not_missing_evidence(self):
        from contextlib import contextmanager
        from haprepair.analysis import analyze, compare
        @contextmanager
        def forwarded(*args): yield 'http://127.0.0.1:9222'
        native=import_android(XML,'meal',390,844)
        native['nodes'].append({'key':'web','type':'Web','text':'','visible':True,
                                'rect':{'x':0,'y':0,'width':390,'height':844}})
        dom=import_android(XML,'meal',390,844)
        dom.update(checks=[],warnings=[],capabilities=['geometry','text','text-metrics','hit-test'])
        jpeg=b'\xff\xd8'+b'fixture pixels'*20+b'\xff\xd9'
        def command(argv,cwd,log,timeout):
            if 'snapshot_display' in argv: return b'success: snapshot display 0'
            if 'recv' in argv: Path(argv[-1]).write_bytes(jpeg)
            return b''
        config={'platform':'harmony','target':'fixture','system_screenshot':True,'native_validation':True,
                'checks':[],'webview':{'socket':'webview_devtools_remote_123','page_url':'http://app'}}
        evidence=[]
        with tempfile.TemporaryDirectory() as folder:
            for status in ('failed','passed','incomplete'):
                measured=copy.deepcopy(dom)
                measured['native_input_validation']={'status':status}
                with patch('haprepair.devices.capture_haptest',side_effect=lambda *a:copy.deepcopy(native)), \
                     patch('haprepair.devices.run_command',side_effect=command), \
                     patch('haprepair.cdp.forwarded_endpoint',side_effect=forwarded), \
                     patch('haprepair.cdp.capture_cdp',return_value=measured), \
                     patch('haprepair.native_visual.validate_native_visual',return_value={'status':'passed'}):
                    evidence.append(capture_device(config,Path(folder)/status,'meal','fixture'))
        before,after,unknown=evidence
        self.assertNotIn('native-overlay-occlusion',analyze(before)['unsupported'])
        self.assertFalse(next(c['passed'] for c in before['checks'] if c['action']=='assert_native_center_delivery'))
        self.assertTrue(next(c['passed'] for c in after['checks'] if c['action']=='assert_native_center_delivery'))
        self.assertEqual(compare(before,after)['unsupported'],[])
        self.assertIn('native-overlay-occlusion',analyze(unknown)['unsupported'])
        self.assertFalse(any(c['action']=='assert_native_center_delivery' for c in unknown['checks']))

    def test_harmony_can_preserve_separate_system_screenshot(self):
        native = import_android(XML, 'meal', 390, 844)
        native['producer'] = 'haptest-viewer'
        jpeg = b'\xff\xd8' + b'jpeg pixels'*20 + b'\xff\xd9'
        def fake_command(argv, cwd, log, timeout):
            if 'snapshot_display' in argv:
                return b'success: snapshot display 0'
            if 'recv' in argv:
                Path(argv[-1]).write_bytes(jpeg)
                return b'FileTransfer finish'
            return b''
        config = {'platform': 'harmony', 'target': 'fixture', 'system_screenshot': True,
                  'checks': [{'action': 'assert_text', 'selector': {'key': 'app:id/save'}, 'value': 'Save'}]}
        with tempfile.TemporaryDirectory() as folder, \
             patch('haprepair.devices.capture_haptest', return_value=native), \
             patch('haprepair.devices.run_command', side_effect=fake_command):
            root = Path(folder)/'capture'
            evidence = capture_device(config, root, 'meal', 'fixture')
            self.assertEqual(evidence['system_screenshot'], 'final/system-screenshot.jpeg')
            self.assertEqual((root/evidence['system_screenshot']).read_bytes(), jpeg)
            self.assertEqual(evidence['screenshot'], 'final/screenshot.png')

    def test_harmony_system_screenshot_requires_success_marker(self):
        native = import_android(XML, 'meal', 390, 844)
        native['producer'] = 'haptest-viewer'
        config = {'platform': 'harmony', 'target': 'fixture', 'system_screenshot': True,
                  'checks': []}
        with tempfile.TemporaryDirectory() as folder, \
             patch('haprepair.devices.capture_haptest', return_value=native), \
             patch('haprepair.devices.run_command', return_value=b'usage: snapshot_display'):
            root = Path(folder)/'capture'
            with self.assertRaisesRegex(RuntimeError, 'did not report success'):
                capture_device(config, root, 'meal', 'fixture')
            self.assertFalse((root/'evidence.json').exists())

    def test_webview_actions_keep_pre_action_native_checks_separate(self):
        from contextlib import contextmanager
        from haprepair.analysis import analyze
        @contextmanager
        def forwarded(*args): yield 'http://127.0.0.1:9222'
        native=import_android(XML,'meal',390,844)
        native['producer']='haptest-viewer'
        post=copy.deepcopy(native)
        post['nodes'][0]['text']='Landing'
        dom=copy.deepcopy(native)
        dom['checks']=[{'action':'assert_text','selector':'#status','value':'Saved','passed':True}]
        dom['warnings']=[]
        config={'platform':'harmony','target':'fixture',
                'pre_webview_checks':[{'action':'assert_text','selector':{'key':'app:id/save'},'value':'Save'}],
                'checks':[{'action':'assert_text','selector':{'key':'app:id/save'},'value':'Landing'}],
                'webview':{'socket':'webview_devtools_remote_123','page_url':'http://app',
                           'actions':[{'action':'click','selector':'#save'}]}}
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.devices.capture_haptest',side_effect=[native,post]), \
             patch('haprepair.cdp.forwarded_endpoint',side_effect=forwarded), patch('haprepair.cdp.capture_cdp',return_value=dom):
            ev=capture_device(config,Path(folder)/'capture','meal','fixture')
            self.assertEqual([c['selector'] for c in ev['checks']],['#status',{'key':'app:id/save'}])
            self.assertEqual(ev['checks'][0]['evidence_phase'],'webview_check_sequence')
            self.assertEqual(ev['checks'][1]['evidence_phase'],'post_webview_native_snapshot')
            self.assertTrue(ev['checks'][1]['passed'])
            self.assertEqual(ev['pre_webview_checks'][0]['evidence_phase'],'native_snapshot')
            self.assertTrue(ev['pre_webview_checks'][0]['passed'])
            self.assertNotIn('native-after-webview-actions',analyze(ev)['unsupported'])
            self.assertEqual(ev['capture_phases']['webview_actions_count'],1)
            self.assertEqual(ev['native_screenshot'],'post-webview/screenshot.png')
            self.assertTrue((Path(folder)/'capture/post-native-evidence.json').is_file())

    def test_failed_post_webview_native_capture_has_no_combined_evidence(self):
        from contextlib import contextmanager
        @contextmanager
        def forwarded(*args): yield 'http://127.0.0.1:9222'
        native=import_android(XML,'meal',390,844)
        dom=copy.deepcopy(native)
        dom['checks']=[]
        dom['warnings']=[]
        config={'platform':'harmony','target':'fixture','checks':[],
                'webview':{'socket':'webview_devtools_remote_123','page_url':'http://app',
                           'actions':[{'action':'click','selector':'#save'}]}}
        with tempfile.TemporaryDirectory() as folder, \
             patch('haprepair.devices.capture_haptest',side_effect=[native,TimeoutError('viewer stale')]), \
             patch('haprepair.cdp.forwarded_endpoint',side_effect=forwarded), \
             patch('haprepair.cdp.capture_cdp',return_value=dom):
            root=Path(folder)/'capture'
            with self.assertRaises(TimeoutError):
                capture_device(config,root,'meal','fixture')
            self.assertFalse((root/'evidence.json').exists())
            self.assertEqual(__import__('json').loads((root/'capture-failed.json').read_text())['stage'],'post-native')

    def test_failed_pre_webview_check_stops_mutating_action(self):
        native=import_android(XML,'meal',390,844)
        config={'platform':'harmony','target':'fixture',
                'pre_webview_checks':[{'action':'assert_text','selector':{'key':'app:id/save'},'value':'Other'}],
                'checks':[],
                'webview':{'socket':'webview_devtools_remote_123','page_url':'http://app',
                           'actions':[{'action':'click','selector':'#save'}]}}
        with tempfile.TemporaryDirectory() as folder, \
             patch('haprepair.devices.capture_haptest',return_value=native), \
             patch('haprepair.cdp.capture_cdp') as cdp:
            root=Path(folder)/'capture'
            with self.assertRaisesRegex(RuntimeError,'Pre-WebView'):
                capture_device(config,root,'meal','fixture')
            cdp.assert_not_called()
            self.assertFalse((root/'evidence.json').exists())
            self.assertEqual(__import__('json').loads((root/'capture-failed.json').read_text())['stage'],'pre-webview-checks')

    def test_failed_webview_action_does_not_leave_success_evidence(self):
        from contextlib import contextmanager
        @contextmanager
        def forwarded(*args): yield 'http://127.0.0.1:9222'
        native=import_android(XML,'meal',390,844)
        config={'platform':'harmony','target':'fixture','checks':[],
                'webview':{'socket':'webview_devtools_remote_123','page_url':'http://app',
                           'actions':[{'action':'click','selector':'#missing'}]}}
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.devices.capture_haptest',return_value=native), \
             patch('haprepair.cdp.forwarded_endpoint',side_effect=forwarded), \
             patch('haprepair.cdp.capture_cdp',side_effect=TimeoutError('click timed out')):
            root=Path(folder)/'capture'
            with self.assertRaises(TimeoutError):
                capture_device(config,root,'meal','fixture')
            self.assertTrue((root/'native-evidence.json').is_file())
            self.assertFalse((root/'evidence.json').exists())
            failure=(root/'capture-failed.json')
            self.assertTrue(failure.is_file())
            self.assertIn('click timed out',failure.read_text(encoding='utf-8'))

    def test_android_capture_replay_and_checks_contract(self):
        calls = []
        def fake_command(argv, cwd, log, timeout):
            calls.append(argv)
            if 'cat' in argv:
                return XML.encode()
            if 'screencap' in argv:
                return b'\x89PNG\r\n\x1a\n' + b'\x00'*8 + struct.pack('>II',390,844)
            return b''
        config = {'platform':'android','target':'fixture-serial','settle_seconds':0,
                  'actions':[{'action':'tap','selector':{'key':'app:id/save'}}],
                  'checks':[{'action':'assert_text','selector':{'key':'app:id/save'},'value':'Save'}]}
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.devices.run_command', side_effect=fake_command):
            ev = capture_device(config, Path(folder)/'capture', 'meal', 'fixture')
            self.assertTrue(ev['checks'][0]['passed'])
            self.assertEqual(ev['producer'], 'adb-uiautomator')
            self.assertTrue(any('tap' in argv for argv in calls))
            self.assertTrue((Path(folder)/'capture/final/hierarchy.xml').is_file())

    def test_harmony_disabled_control_is_preserved(self):
        from haprepair.evidence import import_haptest
        ev = import_haptest({'windowSize':[390,844], 'jsonHierarchy':{'id':'save','text':'Save','enabled':False,
                            'description':'save meal', 'rect':{'x':10,'y':20,'width':90,'height':40},'children':[]}}, 'meal')
        self.assertFalse(ev['nodes'][0]['enabled'])
        self.assertEqual(ev['nodes'][0]['description'], 'save meal')
        with self.assertRaises(ValueError):
            native_action('harmony', {'action':'tap','selector':{'key':'save'}}, ev)

    def test_android_geometry_and_missing_capabilities(self):
        ev = import_android(XML, 'meal', 390, 844)
        self.assertEqual(ev['nodes'][0]['key'], 'app:id/save')
        self.assertEqual(ev['nodes'][0]['rect']['width'], 90)
        self.assertNotIn('hit-test', ev['capabilities'])
        self.assertNotIn('text-metrics', ev['capabilities'])
        with self.assertRaises(ValueError):
            import_android(XML.replace('[100,60]', '[0,60]'), 'meal', 390, 844)

    def test_ambiguous_control_never_silently_selects_first(self):
        ev = import_android(XML, 'meal', 390, 844)
        ev['nodes'].append(copy.deepcopy(ev['nodes'][0]))
        with self.assertRaises(ValueError):
            select_node(ev, {'text': 'Save'})

    def test_actions_are_typed_and_remote_shell_text_rejected(self):
        ev = import_android(XML, 'meal', 390, 844)
        step = {'action': 'tap', 'selector': {'key': 'app:id/save'}}
        self.assertEqual(native_action('android', step, ev), ['shell', 'input', 'tap', '55', '40'])
        self.assertEqual(native_action('harmony', step, ev), ['shell', 'uitest', 'uiInput', 'click', '55', '40'])
        with self.assertRaises(ValueError):
            native_action('android', dict(step, action='text', value='x; touch /sdcard/x'), ev)
        with self.assertRaises(ValueError):
            native_action('android', dict(step, action='shell'), ev)

    def test_process_failure_is_preserved(self):
        import sys
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(RuntimeError):
                run_command([sys.executable, '-c', 'import sys; print("failed"); sys.exit(4)'], Path(folder), Path(folder)/'run.json')
            self.assertIn('failed', (Path(folder)/'run.json').read_text())

    def test_command_returns_when_its_background_child_keeps_output_open(self):
        import os
        import signal
        import sys
        import time
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # ponytail: keep inherited output handles, but avoid a Windows temporary-directory cwd lock.
            script = ('import subprocess, sys; from pathlib import Path; '
                      'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"], '
                      'cwd=Path(sys.executable).parent, stdout=sys.stdout, stderr=sys.stderr); '
                      'Path(sys.argv[1]).write_text(str(child.pid)); print("background-ready", flush=True)')
            started = time.monotonic()
            try:
                output = run_command([sys.executable, '-c', script, str(root/'child.pid')],
                                     root, root/'run.json', timeout=1.5)
                self.assertIn(b'background-ready', output)
                self.assertLess(time.monotonic() - started, 3)
            finally:
                if (root/'child.pid').exists():
                    try:
                        os.kill(int((root/'child.pid').read_text()), signal.SIGTERM)
                    except OSError as error:
                        if not isinstance(error, ProcessLookupError) and getattr(error, 'winerror', None) != 87:
                            raise


class CrossPlatformTests(unittest.TestCase):
    def pair(self):
        a = import_android(XML, 'meal', 390, 844)
        b = copy.deepcopy(a)
        b['producer'] = 'haptest-viewer'
        b['nodes'][0]['key'] = 'save'
        for ev in (a, b):
            ev['state_token'] = 'meal-fixture-v1'
            ev['checks'] = [{'action': 'assert_text', 'passed': True}]
        mapping = [{'id': 'save', 'left': {'key': 'app:id/save'}, 'right': {'key': 'save'}}]
        return a, b, mapping

    def test_native_missing_observations_not_pass(self):
        result = compare_platforms(*self.pair())
        self.assertEqual(result['verdict'], 'incomplete')
        self.assertIn('occlusion', result['unsupported'])
        self.assertEqual(result['differences'], [])

    def test_state_mismatch_and_missing_mapping_are_rejected(self):
        a, b, mapping = self.pair()
        b['state_token'] = 'different'
        with self.assertRaises(ValueError):
            compare_platforms(a, b, mapping)
        with self.assertRaises(ValueError):
            compare_platforms(a, a, [])

    def test_missing_node_and_text_change_reported(self):
        a, b, mapping = self.pair()
        b['nodes'][0]['text'] = 'Discard'
        result = compare_platforms(a, b, mapping)
        self.assertEqual(result['differences'][0]['kind'], 'text-mismatch')
        b['nodes'] = []
        self.assertEqual(compare_platforms(a, b, mapping)['differences'][0]['kind'], 'missing-or-ambiguous')

    def test_responsive_coordinates_not_automatically_defect(self):
        a, b, mapping = self.pair()
        b['nodes'][0]['rect']['x'] = 200
        self.assertEqual(compare_platforms(a, b, mapping)['differences'], [])
