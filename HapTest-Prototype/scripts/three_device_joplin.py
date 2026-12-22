"""Bounded three-form Harmony pilot. Native UI only; no reset or model calls."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
import consistency_harmony_joplin as original
from haprepair.devices import select_node
from haprepair.evidence import timestamp, write_json
from haprepair.pipeline import IGNORED_SOURCE_NAMES, tree_hashes
from stage6_native_qualify import NativeDevice

ROLES = ('phone', 'tablet', '2in1')
LABELS = {'phone': '手机', 'tablet': '平板', '2in1': '电脑'}


def note_fixture(output: Path) -> dict:
    suffix = hashlib.sha256(str(output.resolve()).encode('utf-8')).hexdigest()[:12]
    return {'title': 'HapTestThree' + suffix, 'body': 'SameSourceSameTask\nThreeNativeDevices'}


def input_onboarding_present(evidence: dict) -> bool:
    observed = {(node.get('key'), node.get('type'), node.get('text')) for node in evidence.get('nodes', [])
                if node.get('window_focused') is not False}
    return {('Paf.Permission.button_cancel', 'Button', '取消'),
            ('Paf.Permission.button_confirm', 'Button', '同意')}.issubset(observed)


def validate_devices(devices: dict) -> None:
    if set(devices) != set(ROLES):
        raise ValueError('Exactly phone, tablet and 2in1 are required')
    targets = [devices[role].get('target') for role in ROLES]
    if any(not re.fullmatch(r'127\.0\.0\.1:\d{1,5}', target or '') for target in targets) or len(set(targets)) != 3:
        raise ValueError('Three independent local HDC targets are required')
    if any(devices[role].get('api') != '21' or devices[role].get('deviceType') != role for role in ROLES):
        raise ValueError('Actual native API and device types must match the declared roles')


def compare_content(expected: dict, actual: dict) -> dict:
    if set(expected) != {'title', 'body'} or not expected.get('title'):
        raise ValueError('Independent complete title/body expectations are required')
    observed = set(actual) == set(ROLES) and all(isinstance(actual[role], dict) and
                    set(actual[role]) == {'title', 'body'} for role in ROLES)
    same = observed and all(actual[role] == actual['phone'] for role in ROLES)
    correct = observed and all(actual[role] == expected for role in ROLES)
    return {'status': 'passed' if correct else 'failed' if observed else 'error',
            'expected': expected, 'actual': actual, 'same_across_devices': bool(same)}


def execute_barriers(roles, steps, progress=None) -> list[dict]:
    """Each phase waits for every real device, including in failure paths."""
    history = []
    with ThreadPoolExecutor(max_workers=len(roles)) as executor:
        for name, operation in steps:
            def invoke(role):
                record = {'started_at': timestamp()}
                try:
                    record.update(status='completed', value=operation(role))
                except Exception as error:
                    record.update(status='error', error=str(error), traceback=traceback.format_exc())
                record['finished_at'] = timestamp()
                return record
            futures = {role: executor.submit(invoke, role) for role in roles}
            results = {role: future.result() for role, future in futures.items()}
            packet = {'step': name, 'results': results,
                      'status': 'completed' if all(row['status'] == 'completed' for row in results.values()) else 'error'}
            history.append(packet)
            if progress:
                progress(history)
            if packet['status'] == 'error':
                break
    return history


class PilotRunner(original.HarmonyRunner):
    """Reuse qualified native input methods without weakening the frozen phone guard."""
    def __init__(self, role: str, target: str, source: Path, hap: Path, output: Path, fixture: dict):
        self.role, self.target, self.fixture = role, target, fixture
        self.source, self.hap, self.output = source, hap, output
        output.mkdir(parents=True, exist_ok=False)
        self.device = NativeDevice('harmony', output)
        self.device.target, self.device.bundle = target, original.BUNDLE
        self.capture_count, self.database_count = 0, 0
        self.task, self.ids, self.original_rows, self.previous_links = 'pilot', {}, {}, []
        self.result = {'role': role, 'target': target, 'started_at': timestamp(), 'actions': [],
                       'checks': [], 'observations': [], 'screenshots': [], 'databases': [],
                       'generation_requests': 0, 'fixture': fixture, 'verdict': 'running'}
        self.persist()

    def persist(self, checks=None) -> None:
        if checks is not None:
            self.result['checks'] = checks
        write_json(self.output / 'report.json', self.result)

    def capture(self, label: str) -> dict:
        self.capture_count += 1
        folder = self.output / 'observations' / f'{self.capture_count:04}-{re.sub(r"[^A-Za-z0-9_-]", "-", label)}'
        evidence = self.device.snapshot(folder)
        raw = json.loads((folder / 'native.json').read_text(encoding='utf-8-sig'))
        windows = raw.get('children', [])
        for node in evidence['nodes']:
            parts = node['path'].split('/')
            if len(parts) > 1 and parts[1].isdigit() and int(parts[1]) < len(windows):
                attributes = windows[int(parts[1])].get('attributes', {})
                if attributes.get('bundleName'):
                    node['window_bundle'] = attributes['bundleName']
                    node['window_focused'] = attributes.get('focused') == 'true'
        focus = self.command('shell', 'aa', 'dump', '-l')
        foreground = original.foreground_verified(focus)
        self.device.screen(folder)
        relative = folder.relative_to(self.output).as_posix()
        evidence.update(target=self.target, device_type=self.role, bundle=original.BUNDLE,
                        foreground_verified=foreground, foreground_dump=focus, captured_at=timestamp(),
                        hierarchy_observed_monotonic=time.monotonic(), evidence=relative + '/evidence.json',
                        screenshot=relative + '/native.png', task=self.task)
        write_json(folder / 'evidence.json', evidence)
        self.result['observations'].append({'label': label, 'task': self.task, 'evidence': evidence['evidence']})
        self.result['screenshots'].append(evidence['screenshot'])
        self.persist()
        if input_onboarding_present(evidence):
            raise RuntimeError('Huawei IME first-use consent overlay blocks native input; no consent accepted by runner')
        if not foreground:
            raise RuntimeError('Research application is not the actual foreground mission; interrupted evidence preserved')
        return evidence

    def wait(self, label, predicate, timeout=20):
        return super().wait(label, predicate, timeout)

    def identity(self) -> dict:
        return {'target': self.target,
                'api': self.command('shell', 'param', 'get', 'const.ohos.apiversion').strip(),
                'deviceType': self.command('shell', 'param', 'get', 'const.product.devicetype').strip()}

    def install_start(self) -> dict:
        marker = self.command('install', str(self.hap))
        if not re.search(r'(?i)install.*success|success.*install', marker):
            raise RuntimeError('The selected HAP did not report install success; no uninstall/reset attempted')
        self.result['installed_metadata_raw'] = self.command('shell', 'bm', 'dump', '-n', original.BUNDLE)
        self.result['installed_byte_hash'] = {'status': 'unverified', 'reason': 'Protected installed HAP bytes are not inferred from installer success'}
        self.command('shell', 'power-shell', 'wakeup')
        self.command('shell', 'uitest', 'uiInput', 'keyEvent', 'Home')
        self.start()
        return {'started': True, 'hap_sha256': original.sha256(self.hap)}

    def new_note(self):
        self.button('+ 新建笔记')
        expected = {'title': '无标题', 'body': ''}
        actual, _, _ = self.observe_editor_content('new-editor', expected)
        if actual != expected:
            raise RuntimeError('New editor is not empty; refusing to replace potentially existing user content')
        return True

    def reopen(self) -> dict:
        self.wait('saved-note-listed', lambda ev: bool(select_node(ev, {'type': 'Text', 'text': self.fixture['title']})))
        self.tap('reopen-saved-note', {'type': 'Text', 'text': self.fixture['title']})
        actual, _, final = self.observe_editor_content('reopened-note', self.fixture, timeout=20)
        self.result['final_screenshot'] = final['screenshot']
        self.result['final_content'] = actual
        self.result['verdict'] = 'passed' if actual == self.fixture else 'failed'
        self.persist()
        return actual


def write_report(output: Path, result: dict) -> None:
    write_json(output / 'report.json', result)
    sections = []
    for role in ROLES:
        packet = result.get('devices', {}).get(role, {})
        screenshot = packet.get('final_screenshot') or (packet.get('screenshots') or [None])[-1]
        image = f'<img src="{html.escape(role + "/" + screenshot, quote=True)}" alt="{LABELS[role]}真实截图">' if screenshot else '<p>尚无截图</p>'
        sections.append(f'<section><h2>{LABELS[role]}</h2><p>{html.escape(packet.get("target", ""))}</p>{image}<pre>{html.escape(json.dumps(packet.get("final_content"), ensure_ascii=False, indent=2))}</pre></section>')
    steps = ''.join(f'<li>{html.escape(row["step"])}：{html.escape(row["status"])}</li>' for row in result.get('steps', []))
    errors = [row.get('error') for step in result.get('steps', []) for row in step['results'].values() if row.get('error')]
    page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>鸿蒙三端一致性现场</title><style>body{font:16px system-ui;background:#eef2f6;color:#142638;margin:24px}main{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}section{background:white;padding:16px;border-radius:12px;min-width:0}img{width:100%;transform:scaleY(-1)}pre{white-space:pre-wrap;overflow-wrap:anywhere}@media(max-width:850px){main{grid-template-columns:1fr}}</style>'
    page += f'<h1>鸿蒙三端一致性现场：{html.escape(result["verdict"])}</h1><p>三台真实模拟器，按业务步骤屏障推进；截图先后采集，非毫秒级同步。原始PNG保留，页面仅垂直翻转预览。</p><main>{"".join(sections)}</main><h2>实际步骤</h2><ol>{steps}</ol><pre>{html.escape(chr(10).join(errors))}</pre><p>仅本轮创建、保存、重开测试；不是旧八任务三端验收，不是模型修复结果。安装后受保护HAP字节未核实。</p></html>'
    (output / 'report.html').write_text(page, encoding='utf-8')


def run(source: Path, hap: Path, baseline: Path, output: Path, targets: dict) -> dict:
    output = output.resolve()
    if output.exists() or not output.is_relative_to((ROOT / 'out').resolve()):
        raise ValueError('Fresh output strictly under project/out required')
    source, hap = source.resolve(), hap.resolve()
    if not str(hap).isascii() or not source.is_dir() or not hap.is_file():
        raise ValueError('Existing built source and ASCII HAP path required')
    before = json.loads(baseline.read_text(encoding='utf-8-sig'))
    hashes = tree_hashes(source, IGNORED_SOURCE_NAMES)
    if hashes != before.get('source_hashes') or str(source) != str(Path(before['source']).resolve()):
        raise ValueError('Source differs from the preserved baseline build record')
    if original.sha256(hap) != before.get('hap_sha256'):
        raise ValueError('HAP differs from the preserved baseline build record')
    metadata = original.hap_metadata(hap)
    if not set(ROLES).issubset(metadata['module']['deviceTypes']):
        raise ValueError('Built application does not declare all three forms')
    frozen = original.frozen_test_hashes()
    output.mkdir(parents=True)
    fixture = note_fixture(output)
    shutil.copyfile(Path(__file__), output / 'adapter-snapshot.py')
    result = {'started_at': timestamp(), 'verdict': 'running', 'scope': 'Native create/save/reopen on phone/tablet/2in1; no model requests',
              'source': str(source), 'source_hashes': hashes, 'hap': str(hap), 'hap_sha256': original.sha256(hap),
              'baseline': str(baseline.resolve()), 'frozen_test_hashes': frozen, 'fixture': fixture,
              'adapter_sha256': original.sha256(Path(__file__)), 'protocol_version': 'three-native-pilot-v3',
              'devices': {}, 'steps': [], 'generation_requests': 0}
    runners = {role: PilotRunner(role, targets[role], source, hap, output / role, fixture) for role in ROLES}
    def progress(history):
        result.update(steps=history, devices={role: runner.result for role, runner in runners.items()})
        write_report(output, result)
        print(json.dumps({'step': history[-1]['step'], 'status': history[-1]['status']}, ensure_ascii=True), flush=True)
    try:
        identities = {role: runner.identity() for role, runner in runners.items()}
        validate_devices(identities)
        result['device_identities'] = identities
        steps = [('install-start', lambda role: runners[role].install_start()),
                 ('new-note', lambda role: runners[role].new_note()),
                 ('same-title', lambda role: runners[role].fill('title', fixture['title'])),
                 ('same-body', lambda role: runners[role].fill('body', fixture['body'])),
                 ('save-return', lambda role: runners[role].save_back()),
                 ('reopen-observe', lambda role: runners[role].reopen())]
        history = execute_barriers(ROLES, steps, progress)
        if history[-1]['status'] == 'error':
            result['verdict'] = 'error'
        else:
            result['comparison'] = compare_content(fixture, {role: runner.result.get('final_content') for role, runner in runners.items()})
            result['verdict'] = result['comparison']['status']
    except Exception as error:
        result.update(verdict='error', error=str(error), traceback=traceback.format_exc())
    finally:
        result.update(finished_at=timestamp(), devices={role: runner.result for role, runner in runners.items()},
                      source_unchanged=tree_hashes(source, IGNORED_SOURCE_NAMES) == hashes,
                      frozen_tests_unchanged=original.frozen_test_hashes() == frozen,
                      adapter_unchanged=original.sha256(Path(__file__)) == result['adapter_sha256'],
                      hap_unchanged=original.sha256(hap) == result['hap_sha256'])
        if not all(result[key] for key in ('source_unchanged', 'frozen_tests_unchanged', 'hap_unchanged', 'adapter_unchanged')):
            result['verdict'] = 'error'
        write_report(output, result)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--hap', required=True, type=Path)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--targets', nargs=3, required=True, metavar='ROLE=TARGET')
    args = parser.parse_args()
    targets = dict(value.split('=', 1) for value in args.targets)
    result = run(args.source, args.hap, args.baseline, args.out, targets)
    print(json.dumps({'verdict': result['verdict'], 'out': str(args.out), 'error': result.get('error')}, ensure_ascii=True), flush=True)
    raise SystemExit(0 if result['verdict'] == 'passed' else 2)
