"""Same boot, installation and recording as run_devices.py (unchanged, hashed in every report), for the package with both fixes.

usage: run_fixed.py <role> <faults,fixed|fixed> [folder suffix]
"""
import json
from pathlib import Path
import shutil
import sys

import run_devices as base

HERE = Path(__file__).resolve().parent


def run(role, variants, suffix):
    if shutil.disk_usage(HERE).free < 12*1024**3:
        raise SystemExit('磁盘空间不足 12 GB')
    spec = base.importlib.util.spec_from_file_location('layout_window_scope', base.CONTROLLER/'verify_candidate.py')
    window = base.importlib.util.module_from_spec(spec)
    spec.loader.exec_module(window)
    free = base.wait_for_memory(60)
    print(role, '可用内存', free, flush=True)
    folder = HERE/f'device-{role}{suffix}'
    hook, device = base.boot(role, folder, base.read(HERE/(variants[0]+'-build.json'))['application'])
    summary = {}
    with hook, base.device_lease(), device as guest:
        assert guest['reused'] is False
        for variant in variants:
            runner = base.make_runner(role, variant, guest['target'], window)
            result = runner.walk() if variant == 'faults' else runner.run()
            summary[variant] = dict(verdict=result['verdict'], error=result.get('harness_error'), hap=result['hap_sha256'],
                                    checks={c['id']: c['status'] for c in result['checks']}, captures=len(result['observations']))
            print(role, variant, json.dumps(summary[variant], ensure_ascii=False), flush=True)
    assert base.read(folder/'closed.json')['closed']
    base.write_json(HERE/f'summary-{role}{suffix}.json', dict(role=role, freeMemoryMiB=free, closed=True, variants=summary))


if __name__ == '__main__':
    role, variants = sys.argv[1], sys.argv[2].split(',')
    assert role in base.ROLES and set(variants) <= {'faults', 'fixed'}
    run(role, variants, sys.argv[3] if len(sys.argv) > 3 else '')
