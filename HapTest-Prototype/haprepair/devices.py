"""Fixed native tasks; real captures remain distinct from protocol fixtures."""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

from .evidence import capture_haptest, timestamp, write_json
from .repair import digest


def resolve_tool(tool: str) -> str | None:
    resolved = shutil.which(tool)
    if resolved:
        return str(Path(resolved).resolve())
    if tool == 'adb':
        portable = Path(__file__).resolve().parents[1]/'.tools/android/platform-tools/adb.exe'
        if portable.is_file():
            return str(portable)
    return None


def run_command(argv: list[str], cwd: Path, log: Path, timeout: float = 120) -> bytes:
    if not isinstance(argv, list) or not argv or not all(isinstance(v, str) and v and '\x00' not in v for v in argv):
        raise ValueError('Command must be a nonempty argument array')
    if not 0 < timeout <= 1800:
        raise ValueError('Timeout must be between 0 and 1800 seconds')
    started = time.monotonic()
    record = {'argv': argv, 'cwd': str(cwd), 'started_at': timestamp()}
    try:
        # A detached server may inherit its launcher's output handles. File-backed
        # capture lets us wait for the launcher without waiting for server EOF.
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                result = subprocess.run(argv, cwd=cwd, stdout=stdout, stderr=stderr, timeout=timeout, shell=False)
            finally:
                stdout.seek(0)
                raw_stdout = stdout.read()
                stderr.seek(0)
                record.update(stdout=raw_stdout.decode('utf-8', 'replace')[:100000],
                              stderr=stderr.read().decode('utf-8', 'replace')[:100000])
        record['returncode'] = result.returncode
        if result.returncode:
            raise RuntimeError(f'Command failed ({result.returncode}); see {log}')
        return raw_stdout
    except Exception as error:
        record['error'] = str(error)
        raise
    finally:
        record['elapsed_seconds'] = round(time.monotonic() - started, 3)
        write_json(log, record)


def import_android(xml: str, scenario: str, width: int, height: int) -> dict:
    if not scenario.strip() or not all(isinstance(n, (int, float)) and math.isfinite(n) and n > 0 for n in (width, height)):
        raise ValueError('Scenario and positive viewport required')
    if len(xml) > 5_000_000 or '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
        raise ValueError('Oversized XML or DTD is unsupported')
    root = ET.fromstring(xml)
    if root.tag != 'hierarchy':
        raise ValueError('Expected Android hierarchy XML')
    nodes = []

    def walk(element, path, parent, depth=0):
        if depth > 150 or len(nodes) >= 20000:
            raise ValueError('Hierarchy limit exceeded')
        if element.tag != 'node':
            raise ValueError('Unexpected hierarchy element')
        a = element.attrib
        bounds = re.fullmatch(r'\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]', a.get('bounds', ''))
        if not bounds:
            raise ValueError('Invalid Android bounds')
        x, y, right, bottom = map(int, bounds.groups())
        if right < x or bottom < y:
            raise ValueError('Reversed Android bounds')
        key = a.get('resource-id') or path
        nodes.append({'key': key, 'resource_id': a.get('resource-id', ''), 'path': path, 'parent': parent,
                      'match': 'id' if a.get('resource-id') else 'structural-path', 'type': a.get('class', ''),
                      'text': a.get('text', ''), 'description': a.get('content-desc', ''),
                      'visible': a.get('visible-to-user') != 'false', 'enabled': a.get('enabled') != 'false',
                      'clickable': a.get('clickable') == 'true',
                      'rect': {'x': x, 'y': y, 'width': right-x, 'height': bottom-y}})
        for index, child in enumerate(element):
            walk(child, f'{path}/{index}', key, depth+1)
    for i, node in enumerate(root):
        walk(node, f'root/{i}', None)
    counts = Counter(n['key'] for n in nodes)
    for n in nodes:
        if counts[n['key']] > 1:
            n['key'] += '@' + n['path']
            n['match'] = 'ambiguous-id'
    return {'schema': 1, 'scenario': scenario, 'producer': 'android-import', 'captured_at': timestamp(),
            'viewport': {'width': width, 'height': height}, 'capabilities': ['geometry', 'text'], 'nodes': nodes,
            'warnings': ['Native XML does not establish text clipping or center hit testing.',
                         'Screenshot and hierarchy are sequential; animations can invalidate alignment.']}


def select_node(evidence: dict, selector: dict, *, allow_missing: bool = False) -> dict | None:
    if not isinstance(selector, dict) or not selector or set(selector) - {'key', 'resource_id', 'text', 'description', 'type', 'scope'}:
        raise ValueError('Use an explicit key/resource_id/text/description/type selector')
    if not all(isinstance(v, str) and v for v in selector.values()):
        raise ValueError('Selector values must be nonempty strings')
    if 'scope' in selector and (selector['scope'] != 'outermost' or selector.get('type') not in ('Web','android.webkit.WebView')):
        raise ValueError('Outermost scope is only supported for explicit native WebView types')
    found = [n for n in evidence['nodes'] if all(n.get(k) == v for k, v in selector.items() if k != 'scope')]
    if selector.get('scope') == 'outermost' and len(found) > 1:
        by_key = {node['key']:node for node in evidence['nodes']}
        hosts = []
        for node in found:
            parent, seen, nested = node.get('parent'), set(), False
            while parent in by_key:
                if parent in seen:
                    raise ValueError('Native parent cycle cannot identify a WebView host')
                seen.add(parent)
                ancestor = by_key[parent]
                if ancestor.get('type') == selector['type']:
                    nested = True
                    break
                parent = ancestor.get('parent')
            if not nested:
                hosts.append(node)
        found = hosts
    if not found and allow_missing:
        return None
    if len(found) != 1:
        raise ValueError(f'Selector must match exactly one node, found {len(found)}')
    return found[0]


def native_action(platform: str, step: dict, evidence: dict) -> list[str]:
    if platform not in ('android', 'harmony') or step.get('action') not in ('tap', 'text','swipe_up'):
        raise ValueError('Native actions support tap/text/swipe_up only')
    n = select_node(evidence, step['selector'])
    r, v = n['rect'], evidence['viewport']
    x, y = int(r['x'] + r['width']/2), int(r['y'] + r['height']/2)
    if not n.get('visible', True) or not n.get('enabled', True) or min(r['width'], r['height']) <= 0 or not (0 <= x < v['width'] and 0 <= y < v['height']):
        raise ValueError('Target is hidden, disabled, empty or outside viewport')
    if step['action'] == 'tap':
        return ['shell', 'input', 'tap', str(x), str(y)] if platform == 'android' else ['shell', 'uitest', 'uiInput', 'click', str(x), str(y)]
    if step['action'] == 'swipe_up':
        top,bottom=max(0,r['y']),min(v['height'],r['y']+r['height'])
        if bottom-top < 100:
            raise ValueError('Swipe requires at least 100 visible physical pixels')
        start,end=round(top+(bottom-top)*.8),round(top+(bottom-top)*.2)
        return (['shell','input','swipe',str(x),str(start),str(x),str(end),'500'] if platform == 'android' else
                ['shell','uitest','uiInput','swipe',str(x),str(start),str(x),str(end)])
    value = step.get('value')
    # Device bridges invoke a remote shell. Avoid shell parsing, IME and escaping ambiguity.
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.@+-]{1,200}', value):
        raise ValueError('Native text currently supports 1..200 ASCII letters/digits/_.@+- only')
    return ['shell', 'input', 'text', value] if platform == 'android' else ['shell', 'uitest', 'uiInput', 'inputText', str(x), str(y), value]


def check_native(evidence: dict, checks: list[dict]) -> list[dict]:
    results = []
    for check in checks:
        item = dict(check, passed=False)
        try:
            n = select_node(evidence, check['selector'])
            r, v = n['rect'], evidence['viewport']
            visible = n.get('visible', True) and min(r['width'], r['height']) > 0
            action = check['action']
            if action == 'assert_visible':
                passed = visible
            elif action == 'assert_text':
                passed = visible and n.get('text') == check['value']
            elif action == 'assert_in_viewport':
                passed = visible and r['x'] >= 0 and r['y'] >= 0 and r['x']+r['width'] <= v['width'] and r['y']+r['height'] <= v['height']
            else:
                raise ValueError('Unsupported native assertion')
            item['passed'] = bool(passed)
        except (ValueError, KeyError, TypeError) as error:
            item['error'] = str(error)
        results.append(item)
    return results


def capture_device(config: dict, output: Path, scenario: str, state_token: str) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError('Device output must be empty')
    platform = config['platform']
    if platform not in ('android', 'harmony'):
        raise ValueError('Expected android or harmony')
    native_validation = config.get('native_validation', False)
    if native_validation and (not config.get('webview') or not config.get('system_screenshot')):
        raise ValueError('Native validation requires device WebView and system_screenshot')
    target = config.get('target', '')
    if not isinstance(target, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]+', target):
        raise ValueError('Explicit device target required')
    if not state_token:
        raise ValueError('Fixed scenario state token required')
    output.mkdir(parents=True, exist_ok=True)
    tool_name = config.get('tool', 'adb' if platform == 'android' else 'hdc')
    tool = resolve_tool(tool_name) or tool_name
    base = [tool, '-s' if platform == 'android' else '-t', target]
    counter = 0

    def command(args):
        nonlocal counter
        counter += 1
        raw = run_command(base + args, output, output/f'commands/{counter:03}.json', 60)
        if args[0] != 'exec-out' and re.search(rb'(?im)^\s*(error:|\[fail\])|\bfailed\b',raw):
            raise RuntimeError('Device command reported failure despite zero exit status')
        return raw

    def snapshot(label):
        folder = output/label
        folder.mkdir()
        if platform == 'harmony':
            ev = capture_haptest(config.get('viewer_url', 'http://127.0.0.1:7789'), folder, scenario, config.get('bundle'), target)
            if config.get('system_screenshot'):
                remote = '/data/local/tmp/haprepair-' + uuid.uuid4().hex + '.jpeg'
                try:
                    with tempfile.TemporaryDirectory(prefix='haprepair-system-') as temporary:
                        local = Path(temporary)/'screen.jpeg'
                        if not str(local).isascii():
                            raise ValueError('HDC screenshot transfer needs an ASCII temporary path')
                        raw = command(['shell', 'snapshot_display', '-f', remote])
                        if b'success: snapshot display' not in raw.lower():
                            raise RuntimeError('System screenshot command did not report success')
                        command(['file', 'recv', remote, str(local)])
                        jpeg = local.read_bytes()
                        if len(jpeg) < 100 or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
                            raise ValueError('System screenshot is not a complete JPEG')
                        (folder/'system-screenshot.jpeg').write_bytes(jpeg)
                finally:
                    try:
                        command(['shell', 'rm', remote])
                    except Exception:
                        pass  # Best-effort cleanup is logged; preserve the capture error.
                ev['system_screenshot'] = 'system-screenshot.jpeg'
                ev['system_screenshot_captured_at'] = timestamp()
                ev['warnings'].append('System JPEG and HapTest hierarchy are sequential, not one atomic snapshot.')
                write_json(folder/'evidence.json', ev)
            return ev
        remote = '/sdcard/haprepair-' + uuid.uuid4().hex + '.xml'
        command(['shell', 'uiautomator', 'dump', remote])
        try:
            xml = command(['exec-out', 'cat', remote]).decode('utf-8')
        finally:
            command(['shell', 'rm', remote])
        png = command(['exec-out', 'screencap', '-p'])
        if not png.startswith(b'\x89PNG\r\n\x1a\n') or len(png) < 24:
            raise ValueError('Android screenshot is not PNG')
        width, height = struct.unpack('>II', png[16:24])
        (folder/'screenshot.png').write_bytes(png)
        (folder/'hierarchy.xml').write_text(xml, encoding='utf-8')
        ev = import_android(xml, scenario, width, height)
        ev.update(producer='adb-uiautomator', screenshot='screenshot.png', target=target)
        if config.get('system_screenshot'):
            ev['system_screenshot'] = 'screenshot.png'
        write_json(folder/'evidence.json', ev)
        return ev

    actions = config.get('actions', [])
    ready_timeout = config.get('initial_ready_timeout_seconds', 0)
    if (isinstance(ready_timeout, bool) or not isinstance(ready_timeout, (int, float))
            or not math.isfinite(ready_timeout) or not 0 <= ready_timeout <= 30):
        raise ValueError('initial_ready_timeout_seconds must be 0..30')
    for index, step in enumerate(actions):
        current = snapshot(f'step-{index:03}')
        if index == 0 and ready_timeout:
            deadline = time.monotonic() + ready_timeout
            polls = 0
            while select_node(current, step['selector'], allow_missing=True) is None:
                if time.monotonic() >= deadline:
                    write_json(output/'capture-failed.json',
                               {'stage':'native-readiness','selector':step['selector'],
                                'polls':polls,'recorded_at':timestamp()})
                    raise TimeoutError('Initial native control did not become available')
                time.sleep(0.5)
                current = snapshot(f'readiness-{polls:03}')
                polls += 1
        argv = native_action(platform, step, current)
        if platform == 'android' and step['action'] == 'text':
            command(native_action(platform, dict(step, action='tap'), current))
        command(argv)
        delay = config.get('settle_seconds', 0.5)
        if not isinstance(delay, (int, float)) or not 0 <= delay <= 5:
            raise ValueError('settle_seconds must be 0..5')
        time.sleep(delay)
    ev = snapshot('final')
    webview_actions=(config.get('webview') or {}).get('actions',[])
    pre_checks=config.get('pre_webview_checks',[]) if webview_actions else config.get('checks',[])
    ev.update(state_token=state_token, target=target, platform=platform,
               actions_sha256=digest(json.dumps(actions, sort_keys=True).encode()),
               checks=check_native(ev, pre_checks), screenshot='final/screenshot.png')
    if ev.get('system_screenshot'):
        ev['system_screenshot'] = 'final/' + ev['system_screenshot']
    if config.get('webview'):
        from .cdp import capture_cdp, forwarded_endpoint, select_socket
        webview=config['webview']
        native_checks=[dict(check,evidence_phase='native_snapshot') for check in ev['checks']]
        ev['checks']=native_checks
        write_json(output/'native-evidence.json',ev)
        if webview_actions and any(check['passed'] is not True for check in native_checks):
            write_json(output/'capture-failed.json',
                       {'stage':'pre-webview-checks','failed_check_indices':
                        [index for index,check in enumerate(native_checks) if check['passed'] is not True],
                        'native_evidence':'native-evidence.json','recorded_at':timestamp()})
            raise RuntimeError('Pre-WebView native checks failed; WebView actions were not run')
        phase='webview'
        try:
            remote_socket=webview.get('socket','auto')
            if remote_socket == 'auto':
                bundle=config.get('bundle','')
                if not re.fullmatch(r'[A-Za-z0-9_.]+',bundle):
                    raise ValueError('Auto WebView discovery requires an explicit application bundle/package')
                pids=command(['shell','pidof',bundle]).decode('utf-8','replace')
                sockets=command(['shell','cat','/proc/net/unix']).decode('utf-8','replace')
                remote_socket=select_socket(sockets,pids)
            with forwarded_endpoint(platform,tool,target,remote_socket,output/'webview-forward') as endpoint:
                web_type = 'Web' if platform == 'harmony' else 'android.webkit.WebView'
                web_selector = {'type':web_type, 'scope':'outermost'}
                frame = select_node(ev, web_selector)['rect'] if native_validation else None
                measured_native = ev
                def before_measurement():
                    nonlocal measured_native
                    measured_native = snapshot('measured-native')
                    measured_native['system_screenshot'] = 'measured-native/'+measured_native['system_screenshot']
                    frame.update(select_node(measured_native,web_selector)['rect'])
                def native_tap(x, y):
                    command((['shell','uitest','uiInput','click'] if platform == 'harmony' else
                             ['shell','input','tap']) + [str(x),str(y)])
                dom=capture_cdp(endpoint,webview['page_url'],output/'webview',scenario,state_token,
                                webview.get('actions',[]),webview.get('checks',[]),
                                source_document=webview.get('source_document'),
                                native_tap=native_tap if native_validation else None, native_frame=frame,
                                expected_stylesheets=webview.get('expected_stylesheets'),
                                before_measurement=before_measurement if native_validation and webview_actions else None,
                                preserve_browser_defaults=webview.get('preserve_browser_defaults',False))
            post_native=None
            if webview_actions or native_validation:
                phase='post-native'
                post_native=snapshot('post-webview')
                post_native.update(state_token=state_token,target=target,platform=platform,
                                    checks=check_native(post_native,config.get('checks',[])),
                                    screenshot='post-webview/screenshot.png')
                if post_native.get('system_screenshot'):
                    post_native['system_screenshot'] = 'post-webview/' + post_native['system_screenshot']
                write_json(output/'post-native-evidence.json',post_native)
        except Exception as error:
            write_json(output/'capture-failed.json',
                       {'stage':phase,'error_type':type(error).__name__,'error':str(error)[:4000],
                        'native_evidence':'native-evidence.json','recorded_at':timestamp()})
            raise
        webview_checks=[dict(check,evidence_phase='webview_check_sequence') for check in dom['checks']]
        post_native_checks=[dict(check,evidence_phase='post_webview_native_snapshot')
                            for check in post_native['checks']] if post_native else []
        webview_captured_at=dom.get('captured_at')
        dom.update(producer=platform+'-webview-cdp',platform=platform,target=target,
                   captured_at=timestamp(),
                   validation_scope='forwarded-device-webview',screenshot='webview/screenshot.png',
                    native_evidence='post-native-evidence.json' if post_native else 'native-evidence.json',
                    native_screenshot=post_native['screenshot'] if post_native else ev['screenshot'],
                    native_system_screenshot=(post_native or ev).get('system_screenshot'),
                   webview_socket=remote_socket,
                   checks=webview_checks+post_native_checks if webview_actions else native_checks+webview_checks,
                   capture_phases={'native_snapshot':'after native actions, before WebView actions',
                                   'webview_snapshot':'after WebView actions, before WebView checks',
                                   'webview_checks':'sequential after WebView snapshot',
                                   'post_webview_native_snapshot':'after WebView checks' if post_native else None,
                                   'webview_actions_count':len(webview_actions),
                                   'native_captured_at':ev.get('captured_at'),
                                   'post_native_captured_at':post_native.get('captured_at') if post_native else None,
                                   'webview_captured_at':webview_captured_at,
                                   'webview_measured_at':dom.get('measured_at')},
                   actions_sha256=digest(json.dumps({'native':actions,'webview':webview_actions},sort_keys=True).encode()),
                   unverified_checks=['native-overlay-occlusion','native-webview-orientation'])
        if webview_actions:
            dom['pre_webview_checks']=native_checks
            dom['pre_webview_evidence']='native-evidence.json'
            dom['warnings'].append('Native post-action checks follow WebView checks; asynchronous changes between snapshots remain possible.')
        dom['warnings'].append('Native and WebView snapshots are sequential; their state equivalence is not independently established.')
        dom['warnings'].append('Forwarding identifies device transport; socket/application correspondence must still be checked on the device.')
        if native_validation:
            from .native_visual import validate_native_visual
            visual = validate_native_visual(output/'webview/screenshot.png',output/measured_native['system_screenshot'],
                                            output/post_native['system_screenshot'],frame,dom)
            same_frame = select_node(post_native, web_selector)['rect'] == frame
            if not same_frame:
                visual.update(status='incomplete',reason='Native WebView frame changed during measurement')
            delivery = dom['native_input_validation']
            dom['native_visual_validation'] = visual
            dom['capture_phases']['native_validation_baseline'] = ('measured-native/evidence.json after WebView actions'
                                                                  if webview_actions else 'native-evidence.json')
            if visual['status'] == 'passed':
                dom['unverified_checks'].remove('native-webview-orientation')
                dom['capabilities'].append('native-webview-raster')
            if visual['status'] == 'passed' and delivery['status'] in ('passed','failed'):
                dom['unverified_checks'].remove('native-overlay-occlusion')
                dom['capabilities'].append('native-center-delivery')
            for name,proof in [('webview_raster',visual),('center_delivery',delivery)]:
                if proof['status'] in ('passed','failed'):
                    dom['checks'].append({'action':'assert_native_'+name, 'passed':proof['status']=='passed',
                                          'evidence_phase':'native_validation'})
            dom['checks'] += post_native_checks if not webview_actions else []
            dom['warnings'].append('Native proof covers the measured WebView raster and interactive centers at capture time; it does not prove every pixel or future app state.')
        write_json(output/'evidence.json',dom)
        return dom
    write_json(output/'evidence.json', ev)
    return ev


def doctor(adb: str = 'adb', hdc: str = 'hdc', required: str = 'harmony') -> dict:
    if required not in ('android', 'harmony', 'both'):
        raise ValueError('Required platform must be android, harmony or both')
    result = {'checked_at': timestamp(), 'devices': {}, 'ready': False, 'required': required}
    for name, tool, args in [('android', adb, ['devices']), ('harmony', hdc, ['list', 'targets'])]:
        resolved = resolve_tool(tool)
        item = {'tool': resolved, 'targets': []}
        if resolved:
            try:
                proc = subprocess.run([resolved] + args, capture_output=True, timeout=15)
                raw = proc.stdout.decode('utf-8', 'replace')
                item['returncode'] = proc.returncode
                item['output'] = raw[:3000]
                if proc.returncode == 0:
                    if name == 'android':
                        item['targets'] = [line.split()[0] for line in raw.splitlines() if len(line.split()) >= 2 and line.split()[1] == 'device']
                    else:
                        item['targets'] = [line.strip() for line in raw.splitlines() if re.fullmatch(r'[A-Za-z0-9_.:-]+', line.strip())]
            except (OSError, subprocess.TimeoutExpired) as error:
                item['error'] = str(error)
        result['devices'][name] = item
    needed = ('android', 'harmony') if required == 'both' else (required,)
    result['ready'] = all(result['devices'][name]['targets'] for name in needed)
    return result
