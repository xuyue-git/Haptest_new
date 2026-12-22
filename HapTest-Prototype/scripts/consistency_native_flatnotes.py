"""Visible Android WebView pilot for real flatnotes; phone/tablet AVDs run serially."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from consistency_flatnotes import (BusinessSuite, IGNORED, RESIZED, TASKS, TITLE, UPDATED,
                                  request, server, verify_test_files)
from stage6_native_qualify import NativeDevice
from haprepair.cdp import connect_cdp, forwarded_endpoint
from haprepair.consistency import summarize, write_report
from haprepair.devices import run_command, select_node
from haprepair.evidence import timestamp, write_json
from haprepair.pipeline import tree_hashes
from haprepair.repair import digest

SDK = (Path.home()/'HapTestAndroidSdk')
APK = (Path.home()/'HapTestAndroidResearch/stage2-verified-v2/app/build/outputs/apk/debug/app-debug.apk')
APK_SHA = '98245c2bc476e6904346f21ec4be66aeceba24e52cff5e9108293ea7717d1070'
TABLET_HOME = ROOT / 'out/consistency-flatnotes-native-profile-20261018/avd'
DEVICES = {'phone': ('HapTest_API36', (Path.home()/'HapTestAndroidAvd'), 5556),
           'tablet': ('HapTest_Flatnotes_PixelTablet_API36', TABLET_HOME, 5558)}
SELECTED = ('T01-create', 'T02-edit-reload', 'T03-search', 'T04-discard', 'T08-failed-save')
DEVICE_URL = 'http://127.0.0.1:8080'


def check_profile(config: dict, device: str) -> bool:
    expected = 'pixel_tablet' if device == 'tablet' else 'pixel_8'
    if config.get('hw.device.name') != expected:
        raise ValueError('Require the actual ' + expected + ' AVD definition; resized phones are not tablets')
    width, height, density = (int(config[key]) for key in ('hw.lcd.width', 'hw.lcd.height', 'hw.lcd.density'))
    if min(width, height, density) <= 0 or (device == 'tablet' and min(width, height) * 160 / density < 600):
        raise ValueError('Invalid display or tablet smallest width below 600dp')
    return True


def native_point(box: dict, frame: dict, visual: dict) -> tuple[int, int]:
    values = [float(item[key]) for item, keys in ((box, ('x', 'y', 'width', 'height')),
              (frame, ('x', 'y', 'width', 'height')), (visual, ('width', 'height', 'offsetLeft', 'offsetTop', 'scale')))
              for key in keys]
    if not all(math.isfinite(value) for value in values) or min(box['width'], box['height'], frame['width'], frame['height'], visual['width'], visual['height']) <= 0:
        raise ValueError('Measured finite positive native and CSS geometry required')
    if (visual['offsetLeft'] or visual['offsetTop'] or abs(visual['scale'] - 1) > .01
            or abs(frame['height'] / frame['width'] * visual['width'] - visual['height']) > 2):
        raise ValueError('Native touch requires unzoomed viewport aligned to measured WebView, without keyboard/overlays')
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    if not (0 <= x < visual['width'] and 0 <= y < visual['height']):
        raise ValueError('Native control center is outside the measured viewport')
    return round(frame['x'] + x * frame['width'] / visual['width']), round(frame['y'] + y * frame['height'] / visual['height'])


def unsupported_checks() -> list[dict]:
    return [{'id': task, 'passed': None, 'status': 'unsupported',
             'expected': 'No pass without actual execution',
             'actual': 'Native adapter does not execute browser resize, desktop shortcut/touch-context or multi-context handoff.'}
            for task in TASKS if task not in SELECTED]


def native_delivery_check(taps: list[dict]) -> dict:
    check = {'id': 'N01-native-save', 'passed': None,
             'expected': 'Real adb touch reaches Save and executes the application handler', 'actual': taps}
    if not taps:
        check.update(status='error', error='No native Save event was measured; input capability remains unverified')
    else:
        check.update(passed=all(tap['trusted_delivery'] for tap in taps),
                     semantic={'native_save_verified': all(tap['trusted_delivery'] for tap in taps)})
    return check


def short_path(path: Path) -> str:
    buffer = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer)):
        raise OSError('Cannot obtain the existing Windows short path')
    return buffer.value


@contextmanager
def emulator(device: NativeDevice, kind: str, output: Path, launch: bool, keep: bool):
    name, home, port = DEVICES[kind]
    config_path = home / (name + '.avd/config.ini')
    config = dict(line.split('=', 1) for line in config_path.read_text(encoding='utf-8').splitlines() if '=' in line)
    check_profile(config, kind)
    device.target = 'emulator-' + str(port)
    record = {'profile': kind, 'avd': name, 'avd_home': str(home), 'config': config,
              'config_sha256': digest(config_path.read_bytes()), 'launched_by_this_run': False, 'visible': True}
    owned = None
    try:
        if launch:
            attached = run_command([device.tool, 'devices'], ROOT, output / 'devices-before.json').decode('utf-8')
            if re.search(r'^emulator-\d+\s', attached, re.M):
                raise ValueError('An Android emulator already exists; this low-memory machine requires serial owned launches')
            env = dict(os.environ, ANDROID_AVD_HOME=short_path(home), ANDROID_HOME=str(SDK), ANDROID_SDK_ROOT=str(SDK))
            argv = [str(SDK / 'emulator/emulator.exe'), '-avd', name, '-port', str(port),
                    '-no-snapshot', '-no-audio', '-gpu', 'software', '-memory', '1536', '-cores', '2',
                    '-timezone', 'Asia/Kuala_Lumpur']
            if kind == 'phone':
                argv.append('-read-only')  # Preserve the pre-existing phone's persistent userdata.
            with (output / 'emulator.log').open('wb') as log:
                owned = subprocess.Popen(argv, env=env, stdout=log, stderr=subprocess.STDOUT)
            record.update(launched_by_this_run=True, launcher_pid=owned.pid, argv=argv, started_at=timestamp())
            write_json(output / 'device-ownership.json', record)
        deadline = time.monotonic() + (240 if launch else 15)
        while True:
            try:
                if device.command('shell', 'getprop', 'sys.boot_completed').strip() == '1':
                    break
            except RuntimeError:
                pass
            if owned is not None and owned.poll() is not None:
                raise RuntimeError('Owned emulator launcher exited; inspect emulator.log')
            if time.monotonic() >= deadline:
                raise TimeoutError('Selected Android AVD did not complete boot')
            time.sleep(2)
        actual_name = device.command('emu', 'avd', 'name').splitlines()[0].strip()
        if actual_name != name:
            raise ValueError('ADB serial belongs to a different AVD')
        record.update(actual_avd_name=actual_name, boot_completed=True)
        yield record
    finally:
        if owned is not None and record.get('boot_completed') and owned.poll() is None:
            for diagnostic_name, diagnostic_argv in (('shutdown-logcat.txt', ('logcat', '-d', '-t', '300')),
                                                     ('last-anr.txt', ('shell', 'dumpsys', 'activity', 'lastanr'))):
                try:
                    (output / diagnostic_name).write_text(device.command(*diagnostic_argv), encoding='utf-8')
                except Exception as error:
                    record[diagnostic_name + '_capture_error'] = repr(error)
        if owned is not None and not keep:
            # Only the exact serial we launched, rechecked against its AVD name. Never kill shared adb.
            try:
                if device.command('emu', 'avd', 'name').splitlines()[0].strip() == name:
                    device.command('emu', 'kill')
                    record['owned_stop_requested_at'] = timestamp()
            except Exception as error:
                record['stop_error'] = repr(error)
            if owned.poll() is None:
                try:
                    owned.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    record['launcher_still_running'] = True
        record['kept_running'] = owned is not None and keep
        record['config_unchanged'] = record['config_sha256'] == digest(config_path.read_bytes())
        write_json(output / 'device-ownership.json', record)


def package_path(locations: str) -> str:
    paths = [line.removeprefix('package:') for line in locations.strip().splitlines()]
    if len(paths) != 1 or not re.fullmatch(r'/data/app/[A-Za-z0-9_./=+~\-]+/base\.apk', paths[0]):
        raise ValueError('Expected one unambiguous installed research base.apk')
    return paths[0]


def wrapper(device: NativeDevice, output: Path) -> dict:
    if not APK.is_file() or digest(APK.read_bytes()) != APK_SHA:
        raise ValueError('Verified research WebView wrapper APK is missing or changed')
    packages = device.command('shell', 'pm', 'list', 'packages', device.bundle).splitlines()
    installed = False
    if 'package:' + device.bundle not in [line.strip() for line in packages]:
        if 'Success' not in device.command('install', str(APK)):
            raise RuntimeError('Research wrapper installation failed')
        installed = True
    locations = device.command('shell', 'pm', 'path', device.bundle).strip()
    installed_path = package_path(locations)
    actual = device.command('shell', 'sha256sum', installed_path).split()[0].lower()
    if actual != APK_SHA:
        raise ValueError('Installed research wrapper differs from the verified APK; refusing to replace it')
    result = {'kind': 'research Android WebView container loading the actual flatnotes web app',
              'native_flatnotes_installation': False, 'package': device.bundle, 'apk': str(APK),
              'apk_sha256': APK_SHA, 'installed_apk_sha256': actual, 'installed_by_this_run': installed}
    write_json(output / 'wrapper.json', result)
    return result


@contextmanager
def reverse(device: NativeDevice, host_url: str):
    remote = 'tcp:' + str(urlsplit(host_url).port)
    mappings = device.command('reverse', '--list')
    if any('tcp:8080' in line.split() for line in mappings.splitlines()):
        raise ValueError('Existing device tcp:8080 reverse mapping must be reviewed, not silently replaced')
    device.command('reverse', 'tcp:8080', remote)
    try:
        yield
    finally:
        device.command('reverse', '--remove', 'tcp:8080')


class NativeSuite(BusinessSuite):
    def __init__(self, page, host: str, data: Path, output: Path, kind: str, device: NativeDevice):
        super().__init__(page, None, DEVICE_URL, data, output, kind)
        self.host, self.device, self.taps = host, device, []

    def observed(self, title: str, expected: str) -> dict:
        original = self.base
        try:
            self.base = self.host
            return super().observed(title, expected)
        finally:
            self.base = original

    def save(self, page=None, *, touch=False, keyboard=False):
        page = page or self.page
        if touch or keyboard:
            raise ValueError('Browser shortcut/touch emulation is outside this native adapter')
        button = page.get_by_role('button', name='Save', exact=True)
        button.scroll_into_view_if_needed()
        page.evaluate('() => document.activeElement.blur()')
        folder = self.output / ('native-save-' + str(len(self.taps) + 1))
        evidence = self.device.snapshot(folder)
        self.device.screen(folder)
        frame = select_node(evidence, {'type': 'android.webkit.WebView', 'scope': 'outermost'})['rect']
        visual = page.evaluate('() => ({width:visualViewport.width,height:visualViewport.height,offsetLeft:visualViewport.offsetLeft,offsetTop:visualViewport.offsetTop,scale:visualViewport.scale})')
        box = button.bounding_box()
        x, y = native_point(box, frame, visual)
        page.evaluate('''() => { window.__flatnotesNativeEvents=[];
          window.__flatnotesNativeListener=e=>window.__flatnotesNativeEvents.push({trusted:e.isTrusted,x:e.clientX,y:e.clientY,save:!!e.target.closest('button')?.textContent.includes('Save')});
          window.addEventListener('click',window.__flatnotesNativeListener,true); }''')
        try:
            with page.expect_response(lambda r: '/api/notes' in r.url and r.request.method in ('POST', 'PATCH')) as pending:
                self.device.command('shell', 'input', 'tap', str(x), str(y))
            response = pending.value
            events = page.evaluate('() => window.__flatnotesNativeEvents')
            delivery = any(event['trusted'] and event['save'] and abs(event['x']-(box['x']+box['width']/2)) <= 3
                           and abs(event['y']-(box['y']+box['height']/2)) <= 3 for event in events)
            proof = {'frame': frame, 'visual_viewport': visual, 'control': box, 'native_point': [x, y],
                     'events': events, 'trusted_delivery': delivery, 'http_status': response.status,
                     'business_handler_intercepted': False, 'native_evidence': folder.name}
            self.taps.append(proof)
            write_json(self.output / 'native-business-taps.json', self.taps)
            if response.status != 200 or not delivery:
                raise RuntimeError('Actual native Save tap did not deliver the trusted control event and successful API response')
            page.get_by_text('Note saved successfully ✓', exact=True).last.wait_for()
        finally:
            page.evaluate('() => {window.removeEventListener("click",window.__flatnotesNativeListener,true);delete window.__flatnotesNativeListener;delete window.__flatnotesNativeEvents;}')

    def search(self):
        self.page.goto(self.base)
        field = self.page.get_by_placeholder('Search...', exact=True)
        field.fill('haptestbeta')
        field.press('Enter')
        result = self.page.get_by_role('link').filter(has_text=TITLE)
        result.wait_for()
        result.click()
        self.page.locator('.toast-viewer').wait_for()
        status, notes = request(self.host, '/api/search?term=haptestbeta')
        titles = sorted(note['title'] for note in notes) if status == 200 else []
        proof = self.proof(TITLE, UPDATED)
        proof.update(search_titles=titles, matches=proof['matches'] and TITLE in titles)
        return proof, {'search_titles': titles, **self.semantic(proof)}

    def failed_save(self):
        # T05 is unsupported; establish its data precondition with actual UI save, without resizing.
        self.open_note()
        self.begin_edit()
        self.edit(RESIZED)
        self.save()
        precondition = self.proof(TITLE, RESIZED)
        proof, semantic = super().failed_save()
        proof['native_precondition'] = precondition
        proof['matches'] = proof['matches'] and precondition['matches']
        return proof, semantic

    def run(self) -> list[dict]:
        checks = []
        for task, operation in zip(SELECTED, (self.create, self.edit_reload, self.search, self.discard, self.failed_save)):
            start = len(self.errors)
            check = {'id': task, 'started_at': timestamp(), 'expected': 'Same business UI/API/file contract; no uncaught application error.'}
            try:
                actual, semantic = operation()
                self.page.wait_for_timeout(1250)  # Observe the known 1000ms editor debounce, not save success.
                check.update(actual=actual, semantic=semantic, passed=bool(actual['matches']) and not self.errors[start:],
                             application_errors=self.errors[start:])
            except Exception as error:
                check.update(status='error', passed=None, error=f'{type(error).__name__}: {error}', application_errors=self.errors[start:])
            check['completed_at'] = timestamp()
            try:
                self.page.screenshot(path=str(self.output / (task + '.png')))
                check['screenshot'] = task + '.png'
            except Exception as error:
                check['capture_error'] = repr(error)
            checks.append(check)
            write_json(self.output / 'checks.json', checks)
            print(json.dumps({'device': self.profile, 'check': task, 'passed': check['passed'], 'error': check.get('error')}, ensure_ascii=False), flush=True)
        checks += unsupported_checks()
        checks.append(native_delivery_check(self.taps))
        write_json(self.output / 'checks.json', checks)
        write_json(self.output / 'browser-observations.json', {'page_errors': self.errors, 'console': self.console, 'api_responses': self.responses})
        return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--setup', type=Path, default=ROOT / 'out/testing-first-setup-20261018/setup.json')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--device', choices=tuple(DEVICES), required=True)
    parser.add_argument('--launch', action='store_true')
    parser.add_argument('--keep-device', action='store_true')
    args = parser.parse_args()
    output = args.out.resolve()
    if not output.is_relative_to(ROOT / 'out') or output.exists():
        raise ValueError('Fresh output inside project out required')
    output.mkdir(parents=True)
    setup = json.loads(args.setup.read_text(encoding='utf-8'))
    source = (args.source or Path(setup['source_root'])).resolve()
    before = tree_hashes(source, IGNORED)
    paths = (Path(__file__), ROOT / 'scripts/consistency_flatnotes.py', ROOT / 'haprepair/consistency.py',
             ROOT / 'scripts/stage6_native_qualify.py', ROOT / 'haprepair/cdp.py', ROOT / 'haprepair/devices.py')
    frozen = {str(path.relative_to(ROOT)): digest(path.read_bytes()) for path in paths}
    write_json(output / 'test-freeze.json', frozen)
    snapshots = output / 'implementation'
    snapshots.mkdir()
    for path in paths:
        (snapshots / path.name).write_bytes(path.read_bytes())
    run = {'profile': args.device, 'checks': [], 'environment': {'kind': 'actual Android emulator WebView'}, 'trace': 'trace.zip'}
    device = NativeDevice('android', output)
    try:
        with emulator(device, args.device, output, args.launch, args.keep_device) as profile:
            run['environment']['profile'] = profile
            run['environment']['wrapper'] = wrapper(device, output)
            with server(setup, source, output / 'server') as (host, data), reverse(device, host):
                device.command('shell', 'am', 'start', '-n', device.bundle + '/com.ooproject.MainActivity')
                deadline = time.monotonic() + 30
                while True:
                    try:
                        identity = device.ready()
                        break
                    except (ValueError, RuntimeError):
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.5)
                run['environment']['identity'] = identity
                run['environment']['display'] = {'size': device.command('shell', 'wm', 'size'), 'density': device.command('shell', 'wm', 'density'),
                    'model': device.command('shell', 'getprop', 'ro.product.model'), 'android': device.command('shell', 'getprop', 'ro.build.version.release'),
                    'sdk': device.command('shell', 'getprop', 'ro.build.version.sdk'), 'guest_ram': device.command('shell', 'cat', '/proc/meminfo').splitlines()[0]}
                (output / 'startup-logcat.txt').write_text(device.command('logcat', '-d', '-t', '300'), encoding='utf-8')
                from playwright.sync_api import sync_playwright
                with forwarded_endpoint('android', device.tool, device.target, identity['socket'], output / 'forward') as endpoint, sync_playwright() as p:
                    browser = connect_cdp(p.chromium, endpoint, preserve_browser_defaults=True)
                    try:
                        pages = [page for context in browser.contexts for page in context.pages]
                        if len(pages) != 1:
                            raise ValueError('Exactly one research WebView page required')
                        page = pages[0]
                        page.set_default_timeout(15000)
                        suite = NativeSuite(page, host, data, output, args.device, device)
                        context = page.context
                        context.tracing.start(screenshots=True, snapshots=True, sources=True)
                        try:
                            page.goto(DEVICE_URL)
                            run['environment']['engine'] = page.evaluate('() => ({userAgent:navigator.userAgent,language:navigator.language,timeZone:Intl.DateTimeFormat().resolvedOptions().timeZone,viewport:{width:innerWidth,height:innerHeight,dpr:devicePixelRatio},touchPoints:navigator.maxTouchPoints})')
                            run['checks'] = suite.run()
                            run['screenshots'] = [item['screenshot'] for item in run['checks'] if item.get('screenshot')]
                            device.screen(output)
                            final = device.snapshot(output / 'native-final')
                            (output / 'final-logcat.txt').write_text(device.command('logcat', '-d', '-t', '600'), encoding='utf-8')
                            dialogs = [node['text'] for node in final['nodes'] if "isn't responding" in node.get('text', '')]
                            if dialogs:
                                run.update(error='Native OS is displaying an application-not-responding dialog', native_system_dialogs=dialogs)
                        finally:
                            context.tracing.stop(path=str(output / 'trace.zip'))
                    finally:
                        browser.close()  # Disconnect only; never close the attached WebView/context.
    except Exception as error:
        run['error'] = f'{type(error).__name__}: {error}'
    write_json(output / 'run.json', run)
    result = summarize([run], (args.device,), TASKS + ('N01-native-save',))
    result.update(scope='Actual Android emulator research WebView containers, not physical devices or native flatnotes packages. DOM fills/clicks and real adb Save taps are recorded separately. T05/T06/T07 unexecuted; no native IME, background, rotation or full accessibility claim.',
                  selected_business_summary=summarize([run], (args.device,), SELECTED), source=str(source), source_unchanged=before == tree_hashes(source, IGNORED),
                  test_hashes=frozen, tests_unchanged=verify_test_files(ROOT, frozen), frontend_assets=tree_hashes(source / 'client/dist'),
                  completed_at=timestamp(), model_generation_requests=0)
    profile = run['environment'].get('profile', {})
    if not result['source_unchanged'] or not result['tests_unchanged'] or profile.get('config_unchanged') is False:
        result.update(verdict='incomplete', integrity_error='Source, tests or device definition changed during observation')
    write_report(output, result)
    print(json.dumps({'report': str(output / 'report.html'), 'verdict': result['verdict'], 'counts': result['counts'], 'error': run.get('error')}, ensure_ascii=False))
    return 2 if run.get('error') else 0


if __name__ == '__main__':
    raise SystemExit(main())
