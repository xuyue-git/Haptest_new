"""New-app native qualification using frozen business checks, with zero model calls."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from haprepair.cdp import connect_cdp, forwarded_endpoint, probe_native_input, select_socket
from haprepair.devices import import_android, native_action, run_command, select_node
from haprepair.evidence import capture_haptest, import_haptest, read_json, timestamp, write_json
from haprepair.pipeline import tree_hashes
from haprepair.repair import digest
from stage4_business import serve
import stage6_business as business
from stage6_audit import FREEZE_SHA, FROZEN

CONTROLS = {'calculator-divide-zero': {'addition', 'decimal', 'division', 'sign'},
            'stopwatch-reset-undefined': {'pointer_start', 'pointer_lap', 'pointer_pause', 'legacy_p', 'paused_reload'}}
ERRORS = {'calculator-divide-zero': '[big.js] Division by zero',
          'stopwatch-reset-undefined': 'closePipWindow is not defined'}


def qualification_passed(packet: dict, variant: str, native_ok: bool) -> bool:
    case = packet.get('case')
    controls = packet.get('actual', {}).get('controls', {})
    if (case not in CONTROLS or set(controls) != CONTROLS[case] or
            not all(value is True for value in controls.values()) or not native_ok or
            packet.get('source_unchanged') is not True or packet.get('loaded_source_matches') is not True or
            'harness_error' in packet):
        return False
    if variant == 'original':
        return packet.get('passed') is False and bool(packet.get('errors')) and set(packet['errors']) == {ERRORS[case]}
    return variant == 'reference' and packet.get('passed') is True and packet.get('errors') == []


class NativeDevice:
    def __init__(self, platform: str, output: Path):
        self.platform, self.output, self.count = platform, output, 0
        self.tool = ((Path.home()/'HapTestAndroidSdk/platform-tools/adb.exe').as_posix() if platform == 'android' else
                     'C:/Program Files/Huawei/DevEco Studio/sdk/default/openharmony/toolchains/hdc.exe')
        self.target = 'emulator-5556' if platform == 'android' else '127.0.0.1:15555'
        self.bundle = 'com.caloriebuddies.androidresearch' if platform == 'android' else 'com.caloriebuddies.harmony'

    def command(self, *args: str) -> str:
        self.count += 1
        raw = run_command([self.tool, '-s' if self.platform == 'android' else '-t', self.target, *args],
                          ROOT, self.output / f'command-{self.count:03}.json', timeout=30)
        text = raw.decode('utf-8', 'replace')
        if re.search(r'\[Fail\]|(?i:device offline|device not found|Can.t find service)', text):
            raise RuntimeError('Native command did not reach the ready research device')
        return text

    def ready(self) -> dict:
        if self.platform == 'android':
            if self.command('shell', 'getprop', 'sys.boot_completed').strip() != '1':
                raise ValueError('Android has not completed boot')
            focus = [line for line in self.command('shell', 'dumpsys', 'window').splitlines() if 'mCurrentFocus' in line]
            if len(focus) != 1 or self.bundle not in focus[0]:
                raise ValueError('Research Android Activity must be the actual foreground')
        else:
            focus = [self.command('shell', 'aa', 'dump', '-l')]
        pid = self.command('shell', 'pidof', self.bundle).strip()
        socket = select_socket(self.command('shell', 'cat', '/proc/net/unix'), pid)
        return {'platform': self.platform, 'target': self.target, 'bundle': self.bundle,
                'pid': pid, 'socket': socket, 'focus': focus}

    def snapshot(self, folder: Path) -> dict:
        folder.mkdir(parents=True, exist_ok=False)
        token = uuid.uuid4().hex
        if self.platform == 'android':
            remote = '/sdcard/stage6-' + token + '.xml'
            marker = self.command('shell', 'uiautomator', 'dump', remote)
            if 'dumped to: ' + remote not in marker:
                raise ValueError('No fresh Android native hierarchy; refusing a stale file')
            raw = self.command('shell', 'cat', remote)
            (folder / 'native.xml').write_text(raw, encoding='utf-8')
            sizes = re.findall(r'(\d+)x(\d+)', self.command('shell', 'wm', 'size'))
            if not sizes:
                raise ValueError('Actual native Android display size unavailable')
            ev = import_android(raw, 'stage6-native', *map(int, sizes[-1]))
        else:
            remote = '/data/local/tmp/stage6-' + token + '.json'
            marker = self.command('shell', 'uitest', 'dumpLayout', '-p', remote)
            if 'DumpLayout saved' not in marker:
                raise ValueError('No fresh Harmony native hierarchy')
            raw = self.command('shell', 'cat', remote)
            (folder / 'native.json').write_text(raw, encoding='utf-8')
            ev = import_haptest(json.loads(raw), 'stage6-native')
        write_json(folder / 'evidence.json', ev)
        return ev

    def screen(self, folder: Path) -> None:
        token = uuid.uuid4().hex
        remote = ('/sdcard/' if self.platform == 'android' else '/data/local/tmp/') + 'stage6-' + token + '.png'
        self.command('shell', 'screencap', '-p', remote) if self.platform == 'android' else self.command('shell', 'uitest', 'screenCap', '-p', remote)
        with tempfile.TemporaryDirectory(prefix='HapTestStage6-') as temporary:
            local = Path(temporary) / 'native.png'
            self.command('pull', remote, str(local)) if self.platform == 'android' else self.command('file', 'recv', remote, str(local))
            data = local.read_bytes()
            if not data.startswith(b'\x89PNG\r\n\x1a\n'):
                raise ValueError('Native system screenshot is not a PNG')
            (folder / 'native.png').write_bytes(data)

    def accept_alert(self, dialog, folder: Path) -> None:
        if dialog.type != 'alert' or dialog.message != 'Divide by 0 error':
            raise ValueError('Unexpected calculator dialog')
        folder.mkdir()
        deadline, poll = time.monotonic() + 8, 0
        while True:
            ev = self.snapshot(folder / f'before-{poll:02}')
            try:
                if self.platform == 'android':
                    select_node(ev, {'resource_id': 'android:id/message', 'text': dialog.message})
                    selector = {'resource_id': 'android:id/button1', 'type': 'android.widget.Button', 'text': 'OK'}
                else:
                    alert = select_node(ev, {'type': 'AlertDialog', 'text': dialog.message})
                    ev = dict(ev, nodes=[node for node in ev['nodes'] if node['path'].startswith(alert['path'] + '/')])
                    selector = {'type': 'Text', 'text': '确定'}
                command = native_action(self.platform, {'action': 'tap', 'selector': selector}, ev)
                break
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                poll += 1
        self.screen(folder)
        self.command(*command)
        deadline, poll = time.monotonic() + 8, 0
        while True:
            after = self.snapshot(folder / f'after-{poll:02}')
            if not any(node.get('text') == dialog.message for node in after['nodes']):
                break
            if time.monotonic() >= deadline:
                raise ValueError('Native calculator alert did not close')
            poll += 1
        write_json(folder / 'choice.json', {'message': dialog.message, 'type': 'alert', 'native_command': command,
                   'choice_actions': 1, 'closed': True, 'dialog_accept_api_calls': 0})


def run_native(output: Path, platform: str, case: str, variant: str) -> dict:
    from playwright.sync_api import sync_playwright
    output = output.resolve()
    if not output.is_relative_to(ROOT / 'out') or output.exists():
        raise ValueError('Fresh output inside project out required')
    if digest((FROZEN / 'freeze.json').read_bytes()) != FREEZE_SHA:
        raise ValueError('Case freeze changed')
    spec = next(row for row in business.SPECS if row['id'] == case)
    pristine = FROZEN / 'pristine' / spec['app']
    reference = ROOT / 'out/stage6-human-positive-v1-20261011' / case
    expected = tree_hashes(pristine)
    if variant == 'reference':
        patch = read_json(reference / 'reference.patch.json')
        expected.update({row['path']: row['after_sha256'] for row in patch['files']})
    selected = pristine if variant == 'original' else reference / 'source'
    if tree_hashes(selected, {'.haprepair-backups'}) != expected:
        raise ValueError('Original/reference source is not the declared frozen tree')
    output.mkdir(parents=True)
    shutil.copyfile(Path(__file__), output / 'runner-snapshot.py')
    source = output / 'source'
    shutil.copytree(selected, source, ignore=shutil.ignore_patterns('.haprepair-backups'))
    device = NativeDevice(platform, output)
    state = {'started_at': timestamp(), 'platform': platform, 'case': case, 'variant': variant,
             'author': 'qualification' if variant == 'original' else 'human-reference',
             'generation_requests': 0, 'freeze_sha256': FREEZE_SHA, 'qualified': False,
             'adapter_sha256': digest(Path(__file__).read_bytes()),
             'scope': 'CDP UI business controls on the actual native engine; separately observed native control centers and actual alert button. No native IME, full visual, real PiP or background timing acceptance.'}
    original_serve = business.serve
    try:
        identity = device.ready()
        state['device_identity'] = identity
        with forwarded_endpoint(platform, device.tool, device.target, identity['socket'], output / 'forward') as endpoint, sync_playwright() as p:
            browser = connect_cdp(p.chromium, endpoint, preserve_browser_defaults=True)
            try:
                pages = [page for context in browser.contexts for page in context.pages]
                if len(pages) != 1:
                    raise ValueError('Exactly one attached research WebView required')
                page = pages[0]
                # An initial network-error document has an opaque origin and cannot access localStorage.
                with serve(source, port=8080) as setup_url:
                    page.goto(setup_url + '/', wait_until='domcontentloaded')
                    page.evaluate('() => {localStorage.removeItem("stopwatchState");document.activeElement.blur();window.scrollTo(0,0);}')
                class AttachedContext:
                    def new_page(self): return page
                    def close(self): pass  # Never close the user's remote WebView.
                class AttachedBrowser:
                    version = browser.version
                    def new_context(self, **_options): return AttachedContext()
                class NativeAlert:
                    def __init__(self, dialog): self.message, self.type, self.dialog = dialog.message, dialog.type, dialog
                    def accept(self): device.accept_alert(self.dialog, output / 'native-alert')
                original_on = page.on
                def subscribe(event, handler):
                    return original_on(event, (lambda dialog: handler(NativeAlert(dialog))) if event == 'dialog' else handler)
                page.on = subscribe
                runtime = {}
                required = business.assets() if spec['app'] == 'calculator-react' else {
                    'https://cdnjs.cloudflare.com/ajax/libs/jquery/3.4.0/jquery.min.js': business.RUNTIME / 'stopwatch-vendor/jquery-3.4.0/dist/jquery.min.js',
                    'https://cdn.jsdelivr.net/npm/bootstrap@5.2.2/dist/js/bootstrap.bundle.min.js': business.RUNTIME / 'stopwatch-vendor/bootstrap-5.2.2/dist/js/bootstrap.bundle.min.js',
                    'https://maxcdn.bootstrapcdn.com/bootstrap/4.0.0/css/bootstrap.min.css': business.RUNTIME / 'stopwatch-vendor/bootstrap-4.0.0/dist/css/bootstrap.min.css'}
                def collect(response):
                    key = urlsplit(response.url).path if spec['app'] == 'calculator-react' else response.url
                    if key in required:
                        try: runtime[key] = digest(response.body())
                        except Exception as error: state.setdefault('runtime_body_errors', []).append({'asset': key, 'error': repr(error)})
                original_on('response', collect)
                business.serve = lambda directory: serve(directory, port=8080)
                _, packet = business.run_case(AttachedBrowser(), spec, source, output / 'business')
                page.on = original_on
                state['business_qualification'] = packet
                state['engine_context'] = page.evaluate('() => ({language:navigator.language,timeZone:Intl.DateTimeFormat().resolvedOptions().timeZone,userAgent:navigator.userAgent})')
                state['runtime_hashes'] = runtime
                state['runtime_matches'] = all(runtime.get(key) == digest(file.read_bytes()) for key, file in required.items())
                page.evaluate('() => document.activeElement.blur()')
                if spec['app'] == 'stopwatch':
                    # Original stopwatch controls are below the first screen; use measured visible centers.
                    page.locator('#start').scroll_into_view_if_needed()
                else:
                    page.evaluate('() => window.scrollTo(0,0)')
                native_ev = device.snapshot(output / 'native-frame')
                frame = select_node(native_ev, {'type': 'android.webkit.WebView' if platform == 'android' else 'Web', 'scope': 'outermost'})['rect']
                page.wait_for_function('frame => Math.abs(frame.height/frame.width*visualViewport.width-visualViewport.height)<=2 && visualViewport.offsetLeft===0 && visualViewport.offsetTop===0 && Math.abs(visualViewport.scale-1)<.01', arg=frame, timeout=5000)
                device.screen(output)
                if platform == 'harmony':
                    capture_haptest('http://127.0.0.1:7794', output / 'haptest', case, device.bundle, device.target)
                evidence = page.evaluate((ROOT / 'haprepair/probe.js').read_text(encoding='utf-8'), {'sourceDocument': 'index.html'})
                if spec['app'] == 'stopwatch':
                    evidence = dict(evidence, nodes=[node for node in evidence['nodes'] if node.get('selector') in ('#start', '#lap', '#reset')])
                native = probe_native_input(page, evidence, lambda x, y: device.command('shell', *(('input', 'tap') if platform == 'android' else ('uitest', 'uiInput', 'click')), str(x), str(y)), frame)
                write_json(output / 'native-pointer.json', native)
                expected_controls = {'#start', '#lap', '#reset'} if spec['app'] == 'stopwatch' else {
                    node['selector'] for node in evidence['nodes'] if node.get('clickable') and node.get('occlusion_observed')}
                measured_controls = {row['selector'] for row in native['controls']}
                native_ok = (native['status'] == 'passed' and bool(expected_controls) and measured_controls == expected_controls
                             and state['runtime_matches'] and tree_hashes(source) == expected)
                state['expected_native_controls'] = sorted(expected_controls)
                state.update(native_frame=frame, native_viewport=evidence['viewport'], browser_version=browser.version,
                             source_matches_declared_patch=tree_hashes(source) == expected,
                             native_pointer=native, qualified=qualification_passed(packet, variant, native_ok))
            finally:
                browser.close()
    except Exception as error:
        state.update(harness_error=repr(error), qualified=False)
    finally:
        business.serve = original_serve
        state.update(completed_at=timestamp(), status='qualified' if state['qualified'] else 'failed-preserved')
        write_json(output / 'qualification.json', state)
    print(json.dumps({'platform': platform, 'case': case, 'variant': variant, 'qualified': state['qualified'],
                      'error': state.get('harness_error'), 'generation_requests': 0}), flush=True)
    return state


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--platform', choices=['android', 'harmony'], required=True)
    parser.add_argument('--case', choices=list(CONTROLS), required=True)
    parser.add_argument('--variant', choices=['original', 'reference'], required=True)
    args = parser.parse_args()
    result = run_native(args.out, args.platform, args.case, args.variant)
    sys.exit(0 if result['qualified'] else 1)
