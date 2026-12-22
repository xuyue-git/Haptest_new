"""Standalone owner of one device lease; survives HTTP-server interruption."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haprepair.evidence import timestamp, write_json
from haprepair.portal_device import device_lease, ensure_device


def supervise_native(argv: list[str], output: Path, record: dict) -> int:
    """Never let an error after Popen release the caller's lease with a live child."""
    with (output / 'native.log').open('w', encoding='utf-8') as log:
        process = subprocess.Popen(argv, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                   env=dict(os.environ, PYTHONIOENCODING='utf-8'))
        try:
            record.update(nativePid=process.pid, nativeArgv=argv)
            write_json(output / 'device-worker.json', record)
            try:
                return process.wait(timeout=1500)
            except subprocess.TimeoutExpired as error:
                raise RuntimeError('原生任务超过等待期限，已停止本轮受管进程，证据保留。') from error
        finally:
            if process.poll() is None:
                # Only this supervisor's live child tree; never a name/global process kill.
                try:
                    if os.name == 'nt':
                        subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'],
                                       capture_output=True, timeout=20)
                    else:
                        process.kill()
                finally:
                    # A failed cleanup keeps the lease until the native child really exits.
                    process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--hap', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    output, source, hap = args.out.resolve(), args.source.resolve(), args.hap.resolve()
    if (not output.is_relative_to((ROOT / 'out/portal-runs').resolve())
            or not source.is_dir() or not hap.is_file() or not str(source).isascii() or not str(hap).isascii()):
        parser.error('Fresh portal output and existing ASCII source/HAP are required')
    if (output / 'device-worker.json').exists() or (output / 'native').exists():
        parser.error('Keep the existing device attempt; a fresh portal run is required')
    output.mkdir(parents=True, exist_ok=True)
    record = {'pid': os.getpid(), 'phase': 'device', 'message': '核实专用手机状态', 'startedAt': timestamp(),
              'source': str(source), 'hap': str(hap), 'output': str(output), 'returncode': None}
    write_json(output / 'device-worker.json', record)
    try:
        with device_lease():
            device = ensure_device(output / 'device')
            record.update(phase='testing', message='正在执行实际原生业务任务', device=device)
            write_json(output / 'device-worker.json', record)
            argv = [sys.executable, '-X', 'utf8', str(ROOT / 'scripts/consistency_harmony_joplin.py'),
                    '--source', str(source), '--hap', str(hap), '--out', str(output / 'native'), '--reset-owned-app']
            code = supervise_native(argv, output, record)
            report_path = output / 'native/report.json'
            result = json.loads(report_path.read_text(encoding='utf-8')) if report_path.is_file() else {}
            if (code not in (0, 1) or result.get('verdict') not in ('passed', 'failed')
                    or not result.get('finished_at') or len(result.get('checks', [])) != 8):
                raise RuntimeError('原生执行未完成或存在执行错误，请查看本轮报告和日志。')
            record.update(phase='finished', message='测试已结束，等待人工审阅', returncode=code, finishedAt=timestamp())
            write_json(output / 'device-worker.json', record)
            return code
    except Exception as error:
        record.update(phase='error', message=str(error), returncode=2, finishedAt=timestamp())
        write_json(output / 'device-worker.json', record)
        (output / 'error.txt').write_text(str(error), encoding='utf-8')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
