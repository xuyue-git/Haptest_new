"""Own the shared device lease through the entire real three-device pilot."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haprepair.evidence import timestamp, write_json
from haprepair.portal_device import device_lease
from haprepair.portal_three import ROLES, verify_build_baseline
from haprepair.portal_consistency import finish_values
from haprepair.portal_three_start import ensure_devices
from scripts.portal_native_job import supervise_native


def supervise(source: Path, hap: Path, baseline: Path, output: Path, plan: Path | None = None, execution_mode='parallel') -> int:
    if execution_mode not in ('parallel', 'sequential'):
        raise ValueError('Invalid collection mode')
    source, hap, baseline, output = source.resolve(), hap.resolve(), baseline.resolve(), output.resolve()
    root = (ROOT / 'out/portal-runs').resolve()
    if (output == root or not output.is_relative_to(root) or not source.is_dir() or not hap.is_file()
            or not baseline.is_file() or not str(source).isascii() or not str(hap).isascii()):
        raise ValueError('Fresh portal output and built ASCII source/HAP with a baseline are required')
    if (output / 'device-worker.json').exists() or (output / 'consistency').exists():
        raise ValueError('Preserve the existing three-device attempt; create a new run')
    output.mkdir(parents=True, exist_ok=True)
    record = {'pid': os.getpid(), 'phase': 'device', 'message': '核实三台实际API21设备',
              'startedAt': timestamp(), 'source': str(source), 'hap': str(hap), 'output': str(output),
              'testMode': 'three-device-consistency', 'executionMode': execution_mode, 'returncode': None}
    write_json(output / 'device-worker.json', record)
    try:
        verify_build_baseline(source, hap, baseline)
        if plan is not None:
            from haprepair.consistency_discovery import validate_plan
            import json
            plan = plan.resolve()
            validate_plan(json.loads(plan.read_text(encoding='utf-8-sig')))
        with device_lease():
            devices = ensure_devices(output / 'consistency-diagnostics') if execution_mode == 'parallel' else {}
            record.update(phase='testing', message='正在逐台采集三端真实观测；当前实例关闭后再启动下一台' if execution_mode == 'sequential' else '正在执行动态发现实际页面并采集三端观测', devices=devices)
            write_json(output / 'device-worker.json', record)
            argv = [sys.executable, '-X', 'utf8', str(ROOT / 'scripts/consistency_dynamic.py'),
                    '--source', str(source), '--hap', str(hap), '--baseline', str(baseline),
                    '--out', str(output / 'consistency'), '--execution-mode', execution_mode]
            if execution_mode == 'parallel':
                argv.append('--targets')
                argv.extend(f'{role}={devices[role]["target"]}' for role in ROLES)
            if plan is not None:
                argv.extend(['--plan', str(plan)])
            if execution_mode == 'sequential':
                # The independent worker keeps the lease through graceful guest cleanup.
                # Do not put owned GUI guests below the legacy force-kill tree timeout.
                from scripts.consistency_dynamic import run
                result = run(source, hap, baseline, output / 'consistency', {}, plan_path=plan,
                             execution_mode='sequential')
                code = {'passed':0,'failed':1}.get(result['verdict'],2)
            else:
                code = supervise_native(argv, output, record)
            values = finish_values({'output': str(output)}, code)
            if values['phase'] == 'error':
                raise RuntimeError(values['stageMessage'])
            record.update(phase='finished', message='动态一致性探索已结束，等待人工审阅',
                          returncode=code, finishedAt=timestamp())
            write_json(output / 'device-worker.json', record)
            return code
    except Exception as error:
        record.update(phase='error', message=str(error), returncode=2, finishedAt=timestamp())
        write_json(output / 'device-worker.json', record)
        (output / 'error.txt').write_text(str(error), encoding='utf-8')
        return 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'hap', 'baseline', 'out'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--execution-mode', choices=('parallel','sequential'), default='parallel')
    args = parser.parse_args()
    return supervise(args.source, args.hap, args.baseline, args.out, args.plan, args.execution_mode)


if __name__ == '__main__':
    raise SystemExit(main())
