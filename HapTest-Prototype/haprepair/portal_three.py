"""Bounded three-device portal support, separate from the frozen phone tasks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess

from .evidence import timestamp, write_json
from .pipeline import IGNORED_SOURCE_NAMES, tree_hashes
from .portal_device import HDC

MODE = 'three-device-pilot'
ROLES = ('phone', 'tablet', '2in1')
STEPS = ('install-start', 'new-note', 'same-title', 'same-body', 'save-return', 'reopen-observe')
SCOPE = '真实 API21 手机、平板、2in1 的创建、保存、重开笔记试验；按业务步骤屏障推进，截图先后采集。仅此最小业务范围，尚未接入模型修复。'


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8-sig'))


def write_build_baseline(source: Path, hap: Path, destination: Path) -> None:
    """Called only after the portal's isolated build and source guards succeed."""
    write_json(destination, {'source': str(source.resolve()),
                             'source_hashes': tree_hashes(source, IGNORED_SOURCE_NAMES),
                             'hap_sha256': _sha(hap), 'built_at': timestamp()})


def verify_build_baseline(source: Path, hap: Path, baseline: Path) -> None:
    record = _read(baseline)
    if (Path(record.get('source', '')).resolve() != source.resolve()
            or tree_hashes(source, IGNORED_SOURCE_NAMES) != record.get('source_hashes')
            or _sha(hap) != record.get('hap_sha256')):
        raise RuntimeError('三端构建基线与实际源码或HAP不符，未连接设备。')


def _command(argv: list[str], output: Path, label: str) -> dict:
    record = {'argv': argv, 'at': timestamp()}
    try:
        result = subprocess.run(argv, capture_output=True, timeout=12)
        record.update(returncode=result.returncode,
                      stdout=result.stdout.decode('utf-8', 'replace'),
                      stderr=result.stderr.decode('utf-8', 'replace'))
    except (OSError, subprocess.TimeoutExpired) as error:
        record.update(returncode=None, stdout='', error=str(error))
    write_json(output / (label + '.json'), record)
    return record


def discover_devices(output: Path, allowed_targets: set[str] | None = None, *, roles=ROLES) -> dict:
    """Reuse connected guests. Never launch, stop, reset or reconfigure a guest."""
    if not roles or len(set(roles)) != len(roles) or not set(roles).issubset(ROLES):
        raise ValueError('Invalid native roles')
    output.mkdir(parents=True, exist_ok=False)
    inventory = {'started_at': timestamp(), 'ready': False, 'devices': {},
                 'autoStartSupported': False, 'policy': 'reuse verified connected API21 guests only'}
    try:
        listed = _command([str(HDC), 'list', 'targets'], output, 'targets')
        if listed['returncode'] != 0:
            raise RuntimeError('无法发现三端HDC目标，诊断已保存。')
        targets = listed['stdout'].splitlines()
        if len(targets) != len(set(targets)):
            raise RuntimeError('HDC目标重复，未执行三端业务操作。')
        for index, target in enumerate(targets):
            target = target.strip()
            if allowed_targets is not None and target not in allowed_targets:
                continue
            if not re.fullmatch(r'127\.0\.0\.1:[0-9]{1,5}', target) or not 0 < int(target.rsplit(':', 1)[1]) < 65536:
                continue
            api = _command([str(HDC), '-t', target, 'shell', 'param', 'get', 'const.ohos.apiversion'], output, f'{index:03}-api')
            kind = _command([str(HDC), '-t', target, 'shell', 'param', 'get', 'const.product.devicetype'], output, f'{index:03}-type')
            role = kind['stdout'].strip()
            if role not in roles:
                continue
            if api['returncode'] != 0 or kind['returncode'] != 0 or api['stdout'].strip() != '21':
                raise RuntimeError(f'三端目标 {target} 的实际类型或API21核实失败。')
            if role in inventory['devices']:
                raise RuntimeError(f'三端角色 {role} 重复，无法唯一选择目标；未自动重启任何实例。')
            inventory['devices'][role] = {'target': target, 'api': '21', 'deviceType': role, 'reused': True}
        missing = set(roles) - set(inventory['devices'])
        if missing:
            raise RuntimeError('三端设备未齐备：缺少 ' + ', '.join(sorted(missing)) + '。请启动已有API21配置后新建测试轮；当前仅复用设备，不会退回手机测试或自动重启。')
        inventory['ready'] = True
        return inventory['devices']
    except Exception as error:
        inventory['error'] = str(error)
        raise
    finally:
        inventory['checked_at'] = timestamp()
        write_json(output / 'devices.json', inventory)


def _screenshot(directory: Path, role: str, value: object) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    base = (directory / role).resolve()
    target = (base / value).resolve()
    if target.is_relative_to(base) and target.suffix.lower() == '.png' and target.is_file():
        return target
    return None


def validate_complete_report(report: dict, directory: Path, returncode: int) -> None:
    """An incomplete observation is a harness error, never an app failure."""
    verdict = report.get('verdict')
    expected = report.get('fixture')
    if (not report.get('finished_at') or verdict not in ('passed', 'failed')
            or returncode not in ((0,) if verdict == 'passed' else (1, 2))
            or any(report.get(key) is not True for key in ('source_unchanged', 'hap_unchanged', 'frozen_tests_unchanged', 'adapter_unchanged'))
            or report.get('generation_requests') != 0 or not isinstance(expected, dict)
            or set(expected) != {'title', 'body'} or not expected['title']
            or any(not isinstance(value, str) for value in expected.values())):
        raise ValueError('三端报告未完成或源码／执行保护检查失败。')
    baseline = _read(directory.parent / 'three-device-build.json')
    if (any(report.get(key) != baseline.get(key) for key in ('source', 'source_hashes', 'hap_sha256'))
            or not Path(report['source']).is_dir() or not report.get('source_hashes')
            or tree_hashes(Path(report['source']), IGNORED_SOURCE_NAMES) != report.get('source_hashes')
            or _sha(Path(report['hap'])) != report.get('hap_sha256')):
        raise ValueError('三端报告对应源码或HAP已变化。')
    devices, identities = report.get('devices', {}), report.get('device_identities', {})
    if set(devices) != set(ROLES) or set(identities) != set(ROLES):
        raise ValueError('三端报告缺少设备实际观测。')
    targets, actual = [], {}
    for role in ROLES:
        device, identity = devices[role], identities[role]
        target = identity.get('target')
        content = device.get('final_content')
        if (identity.get('api') != '21' or identity.get('deviceType') != role
                or not re.fullmatch(r'127\.0\.0\.1:[0-9]{1,5}', target or '')
                or target != device.get('target') or not device.get('actions')
                or not isinstance(content, dict) or set(content) != {'title', 'body'}
                or any(not isinstance(value, str) for value in content.values())
                or _screenshot(directory, role, device.get('final_screenshot')) is None):
            raise ValueError('三端报告设备身份、动作、内容或原始截图不完整。')
        targets.append(target)
        actual[role] = content
    comparison = report.get('comparison', {})
    correct = all(value == expected for value in actual.values())
    same = all(value == actual['phone'] for value in actual.values())
    steps = report.get('steps', [])
    if (len(set(targets)) != 3 or tuple(row.get('step') for row in steps) != STEPS
            or any(row.get('status') != 'completed' or set(row.get('results', {})) != set(ROLES)
                   or any(item.get('status') != 'completed' for item in row['results'].values()) for row in steps)
            or comparison.get('expected') != expected or comparison.get('actual') != actual
            or comparison.get('status') != verdict or comparison.get('same_across_devices') is not same
            or verdict != ('passed' if correct else 'failed')):
        raise ValueError('三端业务步骤屏障或独立预期比较不完整。')


def finish_values(run: dict, returncode: int) -> dict:
    directory = Path(run['output']) / 'three-device'
    path = directory / 'report.json'
    try:
        report = _read(path)
        validate_complete_report(report, directory, returncode)
        return {'phase': 'awaiting_review', 'isActive': False, 'verdict': report['verdict'],
                'reportSha256': _sha(path), 'stageMessage': '三端最小业务试验完成，请审阅三端实际截图与内容；尚未接入模型修复。'}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return {'phase': 'error', 'isActive': False, 'reportSha256': None,
                'stageMessage': '三端设备或执行观测不完整；属于执行错误，请查看实际报告和日志。 ' + str(error)}


def public_values(run: dict) -> dict:
    directory = Path(run['output']) / 'three-device'
    values = {'testMode': MODE, 'scope': SCOPE, 'threeDevices': {}, 'steps': [],
              'canApprove': False, 'canImportResponse': False, 'canRetryModel': False}
    path = directory / 'report.json'
    if not path.is_file():
        return values
    report = _read(path)
    values.update(steps=report.get('steps', []), verdict=report.get('verdict'),
                  reportUrl=f'/artifacts/{run["id"]}/three-device/report.html' if (directory / 'report.html').is_file() else None)
    actions = []
    for role in ROLES:
        packet = report.get('devices', {}).get(role, {})
        image = packet.get('final_screenshot') or (packet.get('screenshots') or [None])[-1]
        image_path = _screenshot(directory, role, image)
        values['threeDevices'][role] = {'target': packet.get('target'), 'finalContent': packet.get('final_content'),
                                      'verdict': packet.get('verdict'),
                                      'screenshotUrl': f'/artifacts/{run["id"]}/three-device/' + image_path.relative_to(directory.resolve()).as_posix() if image_path else None}
        actions.extend(dict(action, role=role) for action in packet.get('actions', []))
    values.update(actionsCount=len(actions), lastAction=actions[-1] if actions else None)
    comparison = report.get('comparison')
    values['checks'] = ([{'id': 'three-device-create-save-reopen', 'name': '三端创建、保存、重开',
                         'status': comparison.get('status'), 'expected': comparison.get('expected'),
                         'actual': comparison.get('actual'),
                         'detail': '三端内容分别与独立预期比较；三端相同仍须内容正确。'}] if comparison else [])
    return values
