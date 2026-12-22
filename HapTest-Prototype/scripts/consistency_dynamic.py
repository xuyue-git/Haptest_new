"""Discover and freeze native three-form UI consistency checks for a Stage app."""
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
from haprepair.consistency_discovery import compare_checkpoint, freeze_plan, inspect_ui, navigation_candidates, validate_plan
from haprepair.devices import native_action, select_node
from haprepair.evidence import timestamp, write_json
from haprepair.pipeline import IGNORED_SOURCE_NAMES, tree_hashes
from haprepair.portal_application import inspect_project, read_hap
from haprepair.native_scope import preparation_blocker, scope_application
from stage6_native_qualify import NativeDevice
from consistency_harmony_joplin import frozen_test_hashes

ROLES = ('phone', 'tablet', '2in1')
ADAPTERS = ('scripts/consistency_dynamic.py', 'haprepair/portal_application.py', 'haprepair/consistency_discovery.py',
            'haprepair/native_scope.py')
LABELS = dict(zip(ROLES, ('手机', '平板', '电脑')))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def foreground_verified(focus: str, application: dict) -> bool:
    mission = ':'.join(application[key] for key in ('bundle', 'module', 'ability'))
    return any(re.search(r'\[#?' + re.escape(mission) + r'\]', block) and
               re.search(r'(?m)^\s*state\s*#FOREGROUND\b', block)
               for block in re.split(r'(?m)(?=^\s*Mission ID\s*#)', focus))


def summary_verdict(checks: list) -> str:
    if not checks or any(c.get('status') not in ('passed', 'failed') for c in checks):
        return 'error'
    return 'failed' if any(c['status'] == 'failed' for c in checks) else 'passed'


def enforce_frozen_checks(point: dict, checks: list, label: str) -> None:
    expected = point.get('check_ids')
    if expected is not None and set(expected) != {row['id'] for row in checks}:
        checks.append({'id': point['id'] + '-case-set' if point.get('id') else 'case-set',
                       'name': label + '：冻结检查项覆盖', 'kind': 'coverage', 'status': 'error',
                       'detail': '实际检查项已变化，不能更换原测试后宣布通过。',
                       'actual': {'expected': expected, 'observed': [row['id'] for row in checks]}, 'evidence': {}})


def parallel(operation) -> dict:
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {role: pool.submit(operation, role) for role in ROLES}
        results, errors = {}, {}
        for role, future in futures.items():
            try:
                results[role] = future.result()
            except Exception as error:
                errors[role] = str(error)
        if errors:
            raise RuntimeError(json.dumps(errors, ensure_ascii=False))
        return results


class NativeApp:
    def __init__(self, role, target, application, output):
        self.role, self.target, self.application, self.output = role, target, application, output
        self.folder = output / role
        self.folder.mkdir()
        self.device = NativeDevice('harmony', self.folder)
        self.device.target, self.device.bundle = target, application['bundle']
        self.count = 0
        self.result = {'target': target, 'role': role, 'actions': [], 'screenshots': [], 'verdict': 'running'}

    def command(self, *args):
        value = self.device.command(*args)
        if '10106102' in value and 'screen is locked' in value:
            raise RuntimeError('系统锁屏阻止应用启动；请手动解锁后再测。未输入密码或改变开发者设置，原始命令日志已保存。')
        if re.search(r'(?im)^\s*(?:error:|\[fail\])|\bfailed\b|permission denied', value):
            raise RuntimeError('Native command failed; raw command log preserved')
        if args[:3] == ('shell', 'uitest', 'uiInput') and 'No Error' not in value:
            raise RuntimeError('Native input has no positive acknowledgement')
        return value

    def capture(self, label):
        self.count += 1
        folder = self.folder / 'observations' / f'{self.count:04}-{re.sub(r"[^A-Za-z0-9_-]", "-", label)}'
        evidence = self.snapshot(folder)
        raw = json.loads((folder / 'native.json').read_text(encoding='utf-8-sig'))
        evidence = scope_application(raw, evidence, self.application['bundle'])
        focus = self.command('shell', 'aa', 'dump', '-l')
        self.device.screen(folder)
        relative = folder.relative_to(self.output).as_posix()
        evidence.update(bundle=self.application['bundle'], target=self.target, role=self.role,
                        captured_at=timestamp(), hierarchy_observed_monotonic=time.monotonic(),
                        foreground_verified=foreground_verified(focus, self.application) and evidence['window_focused'],
                        foreground_dump=focus, evidence=relative + '/evidence.json', screenshot=relative + '/native.png')
        write_json(folder / 'evidence.json', evidence)
        self.result['screenshots'].append(evidence['screenshot'])
        self.result['final_screenshot'] = evidence['screenshot']
        blocker = preparation_blocker(raw)
        if blocker:
            raise RuntimeError('设备初始化未完成（' + LABELS[self.role] + '）：' + blocker)
        return evidence

    def launch(self, restart=False):
        self.prepare_screen()
        if restart:
            marker = self.command('shell', 'aa', 'force-stop', self.application['bundle'])
            if 'success' not in marker.lower():
                raise RuntimeError('Application stop did not report success')
        marker = self.command('shell', 'aa', 'start', '-a', self.application['ability'], '-b',
                              self.application['bundle'], '-m', self.application['module'])
        if 'start ability successfully' not in marker.lower():
            raise RuntimeError('Application launch did not report success')
        return self.stabilize('launch')

    def stabilize(self, label):
        deadline, previous = time.monotonic() + 30, None
        while True:
            try:
                evidence = self.capture(label)
            except ValueError as error:
                if str(error) != 'No fresh Harmony native hierarchy' or time.monotonic() >= deadline:
                    raise
                previous = None
                time.sleep(0.5)
                continue
            data = inspect_ui(evidence)
            if not data['errors'] and data['fingerprint'] == previous:
                return evidence
            previous = data['fingerprint'] if not data['errors'] else None
            if time.monotonic() >= deadline:
                raise RuntimeError('Native UI never reached a stable observable app state: ' + label)

    def install(self, hap):
        marker = self.command('install', str(hap))
        if not re.search(r'(?i)install.*success|success.*install', marker):
            raise RuntimeError('HAP install did not report success; no uninstall or reset attempted')
        self.result['actions'].append({'action': 'install', 'hap_sha256': sha(hap), 'at': timestamp(), 'delivered': True})
        self.result['installed_byte_hash'] = {'status': 'unverified', 'reason': 'Protected installed bytes not read'}
        return self.launch()

    def snapshot(self, folder):
        try:
            return self.device.snapshot(folder)
        except ValueError as error:
            if str(error) == 'Invalid viewport':
                placeholder = json.loads((folder/'native.json').read_text(encoding='utf-8-sig'))
                if placeholder.get('attributes', {}).get('bounds') == '[0,0][0,0]' and placeholder.get('children') == []:
                    raise ValueError('No fresh Harmony native hierarchy') from error
            raise

    def prepare_screen(self):
        """HDC/API readiness precedes display readiness on a cold guest."""
        self.command('shell', 'power-shell', 'wakeup')
        self.command('shell', 'uitest', 'uiInput', 'keyEvent', 'Home')
        deadline = time.monotonic() + 180
        def observe():
            self.startup_ui_count = getattr(self, 'startup_ui_count', 0) + 1
            folder = self.folder/'startup-ui'/f'{self.startup_ui_count:04}'
            evidence = self.snapshot(folder)
            raw = json.loads((folder/'native.json').read_text(encoding='utf-8-sig'))
            return folder, evidence, raw
        def focused_windows(raw):
            return [(i,c.get('attributes', {})) for i,c in enumerate(raw.get('children', []))
                    if c.get('attributes', {}).get('focused') == 'true']
        def screen_ready(raw):
            focused = focused_windows(raw)
            return len(focused) == 1 and bool(focused[0][1].get('bundleName'))
        def lock_scope(evidence, raw):
            focused = focused_windows(raw)
            if len(focused) != 1 or focused[0][1].get('bundleName') != 'com.ohos.sceneboard':
                return dict(evidence, nodes=[])
            prefix = f'root/{focused[0][0]}'
            return dict(evidence, nodes=[n for n in evidence['nodes']
                if n.get('path') == prefix or n.get('path', '').startswith(prefix + '/')])
        while True:
            try:
                folder, evidence, raw = observe()
            except ValueError as error:
                if str(error) != 'No fresh Harmony native hierarchy' or time.monotonic() >= deadline:
                    raise
                time.sleep(2)
                continue
            if screen_ready(raw):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError('系统界面尚无唯一可确认的前台窗口；未启动应用或执行解锁动作。')
            time.sleep(2)
        # Only the observed OS lock screen permits one ordinary swipe. Never enter credentials.
        locked = lambda ev: any(n.get('key') == 'ScreenLockRootComponent' for n in ev['nodes'])
        scoped = lock_scope(evidence, raw)
        if not locked(scoped):
            return
        self.device.screen(folder)
        argv = native_action('harmony', {'action':'swipe_up','selector':{'key':'ScreenLockRootComponent'}}, scoped)
        self.command(*argv)
        self.result['actions'].append(dict(action='system-unlock-gesture', at=timestamp(),
            before=str(folder.relative_to(self.folder)), delivered=True, command=argv))
        deadline = time.monotonic() + 30
        while True:
            time.sleep(1)
            try:
                folder, evidence, raw = observe()
            except ValueError as error:
                if str(error) == 'No fresh Harmony native hierarchy' and time.monotonic() < deadline:
                    continue
                raise
            if screen_ready(raw) and not locked(lock_scope(evidence, raw)):
                return
            if time.monotonic() >= deadline:
                raise RuntimeError('系统锁屏未解除；请手动解锁后再测。未输入密码或改变开发者设置。')

    def tap(self, selector, semantic):
        before = self.capture('before-tap')
        if not before['foreground_verified']:
            raise RuntimeError('App foreground interrupted before tap')
        # Reacquire actual coordinates immediately before each device action.
        node = select_node(before, selector)
        if (node.get('text') or node.get('description') or semantic) != semantic:
            raise RuntimeError('Navigation label changed before tap; no ambiguous action executed')
        argv = native_action('harmony', {'action': 'tap', 'selector': selector}, before)
        row = {'action': 'tap', 'label': semantic, 'selector': selector, 'before': before['evidence'],
               'argv': argv, 'at': timestamp(), 'delivered': False}
        self.result['actions'].append(row)
        self.command(*argv)
        row['delivered'] = True
        return self.stabilize('after-tap')


def write_report(output: Path, result: dict):
    write_json(output / 'report.json', result)
    escape = lambda value: html.escape(str(value), quote=True)
    cards = []
    for role in ROLES:
        device = result['devices'].get(role, {})
        picture = device.get('final_screenshot')
        image = f'<img src="{escape(picture)}" alt="{LABELS[role]}原生截图">' if picture else '<p>尚无实际截图</p>'
        cards.append(f'<section><h2>{LABELS[role]}</h2><p>{escape(device.get("target", ""))}</p>{image}</section>')
    rows = ''.join('<tr><td>' + escape(row['name']) + '</td><td>' +
                   escape({'passed': '一致', 'failed': '存在差异，需审阅', 'error': '无法比较'}.get(row['status'], row['status'])) +
                   '</td><td>' + escape(row.get('detail', '')) + '</td></tr>' for row in result['checks'])
    page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>动态三端一致性</title><style>body{font:15px system-ui;margin:24px;background:#eef2f6;color:#142638}main{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}section{background:white;padding:12px;min-width:0}img{width:100%;transform:scaleY(-1)}td{padding:8px;border-bottom:1px solid #ccd}pre{white-space:pre-wrap;overflow-wrap:anywhere}@media(max-width:850px){main{grid-template-columns:1fr}}</style>'
    page += f'<h1>动态三端一致性：{escape(result["verdict"])}</h1><p>来源：{escape(result["origin"])}；{len(result["checkpoints"])}个实际检查点，{len(result["checks"])}项动态检查。</p><main>{"".join(cards)}</main>'
    page += '<p>采集方式：' + escape(result.get('execution_mode','parallel')) + '；' + escape(result.get('collection',{}).get('scope','')) + '</p>'
    page += '<p>原始PNG保留，页面仅垂直翻转预览。差异是观测候选，须复核合理适配；不等于业务错误。未探索项不计通过。</p><p><a href="plan.json">本轮生成的冻结检查计划</a> · <a href="report.json">逐项实际证据</a></p><table><tr><th>实际生成项</th><th>一致性</th><th>依据与边界</th></tr>' + rows + '</table><h2>覆盖与未探索项</h2><pre>' + escape(json.dumps(result['coverage'], ensure_ascii=False, indent=2)) + '</pre><pre>' + escape(result.get('error', '')) + '</pre></html>'
    (output / 'report.html').write_text(page, encoding='utf-8')


def run(source: Path, hap: Path, baseline: Path, output: Path, targets: dict, plan_path=None,
        recorded=None, max_points=6, max_depth=2, execution_mode='parallel') -> dict:
    source, hap, output = source.resolve(), hap.resolve(), output.resolve()
    if output.exists() or not output.is_relative_to((ROOT / 'out').resolve()):
        raise ValueError('Fresh output under project/out required')
    if not 1 <= max_points <= 8 or not 0 <= max_depth <= 3:
        raise ValueError('Bounded discovery requires 1..8 checkpoints and depth 0..3')
    if execution_mode not in ('parallel', 'sequential') or (recorded and execution_mode != 'parallel'):
        raise ValueError('Invalid execution mode or recorded sequential claim')
    sequential = execution_mode == 'sequential'
    if sequential:
        from haprepair import portal_sequential
        if not targets:
            targets = {role: f'127.0.0.1:{port}' for role, (_, port) in portal_sequential.startup.PROFILES.items()}
    before = json.loads(baseline.read_text(encoding='utf-8-sig'))
    hashes = tree_hashes(source, IGNORED_SOURCE_NAMES)
    if str(source) != str(Path(before['source']).resolve()) or hashes != before['source_hashes'] or sha(hap) != before['hap_sha256']:
        raise ValueError('Actual source/HAP does not match isolated build baseline')
    application = inspect_project(source)
    compiled = read_hap(hap)
    if any(compiled[k] != application[k] for k in ('bundle', 'module', 'ability')) or not set(ROLES).issubset(compiled['deviceTypes']):
        raise ValueError('Compiled app identity differs or does not support all three forms')
    frozen = frozen_test_hashes()
    adapter_names = ADAPTERS + (('haprepair/portal_sequential.py', 'haprepair/portal_three_start.py', 'haprepair/portal_three.py') if sequential else ())
    adapters = {name: sha(ROOT / name) for name in adapter_names}
    replay_plan = None
    if plan_path:
        replay_plan = json.loads(plan_path.read_text(encoding='utf-8-sig'))
        validate_plan(replay_plan)
        if replay_plan.get('execution_mode', 'parallel') != execution_mode:
            raise ValueError('Frozen plan execution mode differs; do not replace the original collection schedule')
        if replay_plan['bundle'] != application['bundle'] or len(replay_plan['checkpoints']) > max_points:
            raise ValueError('Frozen plan app or checkpoint bound differs')
        if any(len(p['path']) > max_depth for p in replay_plan['checkpoints']):
            raise ValueError('Frozen path exceeds the navigation bound')
    output.mkdir(parents=True)
    shutil.copyfile(Path(__file__), output / 'adapter-snapshot.py')
    result = {'protocol_version': 'dynamic-native-v1', 'origin': 'recorded-native-replay' if recorded else 'live-native',
              'plan_mode': 'replay' if replay_plan else 'discovery',
              'execution_mode': execution_mode,
              'application': application, 'source': str(source), 'source_hashes': hashes, 'hap': str(hap), 'hap_sha256': sha(hap),
              'started_at': timestamp(), 'verdict': 'running', 'devices': {}, 'device_identities': {}, 'checkpoints': [], 'checks': [],
              'adapter_hashes': adapters, 'frozen_test_hashes': frozen, 'generation_requests': 0,
              'coverage': {'strategy': 'observed semantic UI; bounded conservative navigation', 'declared_pages': application['pages'],
                           'max_checkpoints': max_points, 'max_depth': max_depth, 'unexplored': [], 'all_pages_tested': False,
                           'data_setup': 'existing guest data preserved; differences may require state/setup review',
                           'geometry_and_pixels_compared': False, 'model_calls': 0}}
    result['collection'] = dict(mode=execution_mode, simultaneous=False,
        scope='逐台分批采集同源应用；不验证实时协同，时间与已有数据差异需审阅。' if sequential else '三端按检查点屏障推进，截图先后采集。',
        sessions=[], currentRole=None)
    if sequential:
        result['coverage']['strategy'] = 'sequential breadth-first batches; only previously observed common safe paths'
    if replay_plan:
        result['replay_origin'] = {key:replay_plan.get(key) for key in ('source_hashes', 'hap_sha256')}
    apps, points, root_observations = {}, [], None

    def publish():
        if not replay_plan and points:
            plan = freeze_plan({'schema': 1, 'bundle': application['bundle'], 'checkpoints': points,
                                'execution_mode': execution_mode,
                                'coverage': result['coverage'], 'source_hashes': hashes, 'hap_sha256': result['hap_sha256'],
                                'adapter_hashes': adapters})
            write_json(output / 'plan.json', plan)
            result['plan_sha256'] = plan['digest']
        elif replay_plan:
            write_json(output / 'plan.json', replay_plan)
            result['plan_sha256'] = replay_plan['digest']
        write_report(output, result)

    def observe(point, observations):
        checks = compare_checkpoint(point['label'], observations)
        if replay_plan:
            enforce_frozen_checks(point, checks, point['label'])
        else:
            point['check_ids'] = [row['id'] for row in checks]
            point['fingerprints'] = {role: inspect_ui(ev)['fingerprint'] for role, ev in observations.items()}
            points.append(point)
        result['checkpoints'].append(dict(point, observations=observations, checks=checks))
        result['checks'].extend(checks)
        publish()

    try:
        if recorded:
            manifest = json.loads(recorded.read_text(encoding='utf-8-sig'))
            result['recorded_manifest'] = str(recorded.resolve())
            result['device_identities'] = manifest['device_identities']
            observations = {}
            for role in ROLES:
                original = Path(manifest['observations'][role]).resolve()
                folder = output / role / 'observations' / 'recorded'
                folder.mkdir(parents=True)
                for name in ('native.json', 'native.png'):
                    shutil.copyfile(original.parent / name, folder / name)
                raw = json.loads((folder / 'native.json').read_text(encoding='utf-8-sig'))
                ev = scope_application(raw, json.loads(original.read_text(encoding='utf-8-sig')), application['bundle'])
                ev.update(evidence=folder.relative_to(output).as_posix() + '/evidence.json',
                          screenshot=folder.relative_to(output).as_posix() + '/native.png', recorded_from=str(original))
                write_json(folder / 'evidence.json', ev)
                observations[role] = ev
                result['devices'][role] = {'target': ev.get('target'), 'screenshots': [ev['screenshot']],
                                           'final_screenshot': ev['screenshot'], 'actions': [], 'verdict': 'recorded'}
            if replay_plan and (len(replay_plan['checkpoints']) != 1 or replay_plan['checkpoints'][0]['path']):
                raise ValueError('A recorded initial state cannot replay navigation checkpoints')
            observe(replay_plan['checkpoints'][0] if replay_plan else {'id': 'entry', 'label': '应用初始界面', 'path': []}, observations)
            result['coverage']['unexplored'].append({'reason': 'recorded replay only; no fresh launch or navigation executed'})
        else:
            if set(targets) != set(ROLES) or len(set(targets.values())) != 3 or any(not re.fullmatch(r'127\.0\.0\.1:\d{1,5}', v) for v in targets.values()):
                raise ValueError('Three independent native roles and local HDC targets required')
            apps = {role: NativeApp(role, targets[role], application, output) for role in ROLES}
            result['devices'] = {role: app.result for role, app in apps.items()}
            if sequential:
                def session(role, batch):
                    return portal_sequential.single_device(role, output / 'sessions' / f'{batch:03}-{role}')
                def progress(role, batch, phase):
                    result['collection'].update(currentRole=role if phase == 'starting' else None, batch=batch, phase=phase)
                    if phase == 'closed':
                        result['collection']['sessions'].append(f'sessions/{batch:03}-{role}/closed.json')
                    publish()
                pending = list(replay_plan['checkpoints']) if replay_plan else [{'id':'entry','label':'应用初始界面','path':[]}]
                result['device_identities'] = portal_sequential.collect(apps, hap, pending, session, observe,
                    result['coverage'], max_points=max_points, max_depth=max_depth, replay=bool(replay_plan), progress=progress)
            else:
                _run_parallel(apps, targets, hap, replay_plan, max_points, max_depth, result, observe, publish, application)
        result['verdict'] = summary_verdict(result['checks'])
    except Exception as error:
        result.update(verdict='error', error=str(error), traceback=traceback.format_exc())
    finally:
        result.update(finished_at=timestamp(), source_unchanged=tree_hashes(source, IGNORED_SOURCE_NAMES) == hashes,
                      hap_unchanged=sha(hap) == result['hap_sha256'], frozen_tests_unchanged=frozen_test_hashes() == frozen,
                      adapter_unchanged=all(sha(ROOT / name) == digest for name, digest in adapters.items()))
        names = {'native.png', 'evidence.json', 'native.json'} | ({'startup.json','closed.json'} if sequential else set())
        result['evidence_hashes'] = {p.relative_to(output).as_posix(): sha(p) for p in output.rglob('*')
                                     if p.is_file() and p.name in names}
        if any(result[key] is not True for key in ('source_unchanged', 'hap_unchanged', 'frozen_tests_unchanged', 'adapter_unchanged')):
            result['verdict'] = 'error'
        for app in apps.values():
            app.result['verdict'] = result['verdict']
        publish()
    return result


def _run_parallel(apps, targets, hap, replay_plan, max_points, max_depth, result, observe, publish, application):
    identities = parallel(lambda role: {'target': targets[role],
        'api': apps[role].command('shell', 'param', 'get', 'const.ohos.apiversion').strip(),
        'deviceType': apps[role].command('shell', 'param', 'get', 'const.product.devicetype').strip()})
    if any(identities[r]['api'] != '21' or identities[r]['deviceType'] != r for r in ROLES):
        raise ValueError('Actual API21 or device identity mismatch')
    result['device_identities'] = identities
    publish()
    root_observations = parallel(lambda role: apps[role].install(hap))
    pending = list(replay_plan['checkpoints']) if replay_plan else [{'id': 'entry', 'label': '应用初始界面', 'path': []}]
    seen_paths = set()
    while pending and len(result['checkpoints']) < max_points:
        point = pending.pop(0)
        path_key = json.dumps(point['path'], sort_keys=True, ensure_ascii=False)
        if path_key in seen_paths:
            continue
        seen_paths.add(path_key)
        observations = root_observations
        if point['path']:
            observations = parallel(lambda role: apps[role].launch(restart=True))
            if any(inspect_ui(observations[r])['fingerprint'] != inspect_ui(root_observations[r])['fingerprint'] for r in ROLES):
                raise RuntimeError('Launch did not restore the observed origin; refusing an unaligned navigation path')
            for action in point['path']:
                permitted = navigation_candidates(observations)['actions']
                if not any(a == action for a in permitted):
                    raise RuntimeError('Frozen navigation is not a currently observed safe common action')
                observations = parallel(lambda role: apps[role].tap(action['by_role'][role], action['label']))
        observe(point, observations)
        if any(inspect_ui(ev)['errors'] for ev in observations.values()):
            result['coverage']['unexplored'].append({'checkpoint': point['id'], 'reason': 'ambiguous or incomplete evidence; no further navigation'})
            continue
        candidates = navigation_candidates(observations, application['sourceHints'])
        result['coverage']['unexplored'].extend(dict(item, checkpoint=point['id']) for item in candidates['skipped'])
        if not replay_plan and len(point['path']) < max_depth:
            for action in candidates['actions']:
                path = point['path'] + [action]
                pending.append({'id': hashlib.sha256(json.dumps(path, sort_keys=True).encode()).hexdigest()[:16],
                                'label': ' / '.join(a['label'] for a in path), 'path': path})
        elif not replay_plan:
            result['coverage']['unexplored'].extend({'checkpoint': point['id'], 'label': a['label'], 'reason': 'depth bound'} for a in candidates['actions'])
    if pending:
        result['coverage']['unexplored'].extend({'label': p['label'], 'reason': 'checkpoint bound'} for p in pending)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'hap', 'baseline', 'out'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--targets', nargs=3, default=[])
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--recorded', type=Path, help='Explicit offline replay manifest; never accepted as a live run')
    parser.add_argument('--execution-mode', choices=('parallel','sequential'), default='parallel')
    args = parser.parse_args()
    result = run(args.source, args.hap, args.baseline, args.out,
                 dict(item.split('=', 1) for item in args.targets), plan_path=args.plan, recorded=args.recorded,
                 execution_mode=args.execution_mode)
    print(json.dumps({'verdict': result['verdict'], 'origin': result['origin'], 'checks': len(result['checks'])}), flush=True)
    raise SystemExit({'passed': 0, 'failed': 1}.get(result['verdict'], 2))
