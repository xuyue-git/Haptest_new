"""Bounded start/reuse of the existing private Harmony phone; no host changes."""
from __future__ import annotations

import json
from contextlib import contextmanager
import os
from pathlib import Path
import shlex
import subprocess
import time

from .evidence import timestamp, write_json
from .emulator_diagnostics import KernelPanicWatch

ROOT = Path(__file__).resolve().parents[1]
EMULATOR = Path('C:/Program Files/Huawei/DevEco Studio/tools/emulator/Emulator.exe')
HDC = Path('C:/Program Files/Huawei/DevEco Studio/sdk/default/openharmony/toolchains/hdc.exe')
PROFILE_NAME = 'HapTest_TestingFirst_API21'
TARGET = '127.0.0.1:15557'
ALIAS = (Path.home()/'AppData/Local/Temp/HapTestHarmonyTestingFirst-20261018')
EXPECTED_PROFILE_ROOT = ROOT / 'out/harmony-testing-first-device-20261018-v1'


@contextmanager
def device_lease(lock_path: Path | None = None):
    """The standalone device supervisor owns this OS lock, including on HTTP exit."""
    path = lock_path or Path.home() / 'HapTestPortalRuns' / '.harmony-device.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a+b')
    acquired = False
    try:
        if path.stat().st_size == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError as error:
            raise RuntimeError('专用设备正在被另一轮测试占用 (another test owns the device)。') from error
        yield
    finally:
        if acquired:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def validate_profile(alias: Path, expected: Path) -> Path:
    if alias.resolve() != expected.resolve() or not alias.is_dir():
        raise RuntimeError('专用模拟器目录身份不符，未启动任何设备。')
    deployed = alias / 'deployed'
    config = deployed / PROFILE_NAME / 'config.ini'
    values = dict(line.split('=', 1) for line in config.read_text(encoding='utf-8').splitlines() if '=' in line)
    required = {'name': PROFILE_NAME, 'hw.cpu.ncore': '2', 'hmApiVersion': '21', 'deviceType': 'phone'}
    if any(values.get(key) != value for key, value in required.items()):
        raise RuntimeError('专用手机配置已变更，需重新核实，系统未修改配置。')
    return deployed


def _path(value: str) -> str:
    return os.path.normcase(os.path.abspath(value)).replace('\\', '/').casefold()


def _owned(process: dict, deployed: Path) -> bool:
    if _path(process.get('ExecutablePath') or '') != _path(str(EMULATOR)):
        return False
    try:
        argv = [part.strip('"') for part in shlex.split(process.get('CommandLine') or '', posix=False)]
        flags = {}
        for key in ('-hvd', '-path', '-hdcport'):
            if argv.count(key) != 1:
                return False
            flags[key] = argv[argv.index(key) + 1]
        return flags['-hvd'] == PROFILE_NAME and _path(flags['-path']) == _path(str(deployed)) \
            and flags['-hdcport'] == '15557'
    except (ValueError, IndexError):
        return False


def validate_inventory(inventory: dict, deployed: Path) -> dict | None:
    matches = [process for process in inventory.get('processes', []) if _owned(process, deployed)]
    owners = set(inventory.get('portOwners', []))
    if len(matches) > 1:
        raise RuntimeError('发现多个同名专用模拟器，先人工核实，未自动重启。')
    process = matches[0] if matches else None
    if owners and (process is None or owners != {process['ProcessId']}):
        raise RuntimeError('15557端口被其他进程占用，未连接或停止该进程。')
    if process is None and float(inventory.get('freeMiB', 0)) < 2200:
        raise RuntimeError('可用内存不足以尝试启动专用模拟器；释放内存后可重新测试。')
    return process


def _inventory() -> dict:
    script = """[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$portalProcesses = @(Get-CimInstance Win32_Process -Filter "Name='Emulator.exe'" | Select-Object ProcessId,ExecutablePath,CommandLine)
$portalOwners = @(Get-NetTCPConnection -LocalPort 15557 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
$portalOperatingSystem = Get-CimInstance Win32_OperatingSystem
@{processes=$portalProcesses;portOwners=$portalOwners;freeMiB=[math]::Floor($portalOperatingSystem.FreePhysicalMemory/1024)} | ConvertTo-Json -Depth 5 -Compress
"""
    result = subprocess.run(['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, timeout=30, encoding='utf-8', errors='replace')
    if result.returncode:
        raise RuntimeError('无法核实设备进程和端口身份，未自动启动。')
    return json.loads(result.stdout.lstrip('\ufeff'))


def _command(argv: list[str], output: Path, label: str, timeout: float = 12) -> dict:
    record = {'argv': argv, 'at': timestamp()}
    try:
        result = subprocess.run(argv, capture_output=True, timeout=timeout)
        record.update(returncode=result.returncode, stdout=result.stdout.decode('utf-8', 'replace'),
                      stderr=result.stderr.decode('utf-8', 'replace'))
    except subprocess.TimeoutExpired:
        record.update(returncode=None, stdout='', error='设备命令等待超时')
    write_json(output / (label + '.json'), record)
    return record


def ensure_device(output: Path) -> dict:
    if os.name != 'nt':
        raise RuntimeError('此设备适配需要当前Windows上的DevEco工具。')
    output.mkdir(parents=True, exist_ok=True)
    if (output / 'device.json').exists() or (output / 'inventory-before.json').exists():
        raise RuntimeError('设备诊断目录已使用，请创建新的测试轮。')
    deployed = validate_profile(ALIAS, EXPECTED_PROFILE_ROOT)
    if not EMULATOR.is_file() or not HDC.is_file():
        raise RuntimeError('未找到已配置的DevEco编译／设备工具。')
    inventory = _inventory()
    write_json(output / 'inventory-before.json', inventory)
    existing = validate_inventory(inventory, deployed)
    process = None
    panic_watch = None if existing is not None else KernelPanicWatch(deployed / PROFILE_NAME / 'kernel.log')
    record = {'target': TARGET, 'profile': PROFILE_NAME, 'startedHere': existing is None, 'ready': False,
              'startedAt': timestamp(), 'scope': '实际API21鸿蒙手机模拟器；平板和电脑未验证'}
    if existing:
        record['pid'] = existing['ProcessId']
    else:
        argv = [str(EMULATOR), '-hvd', PROFILE_NAME, '-path', str(deployed),
                '-imageRoot', (Path.home()/'AppData/Local/Huawei/Sdk').as_posix(), '-hdcport', '15557']
        with (output / 'launcher.stdout.log').open('wb') as stdout, (output / 'launcher.stderr.log').open('wb') as stderr:
            process = subprocess.Popen(argv, cwd=EMULATOR.parent, stdout=stdout, stderr=stderr)
        record.update(pid=process.pid, argv=argv)
    write_json(output / 'device.json', record)
    deadline = time.monotonic() + 150
    attempt = 0
    def check_kernel():
        event = panic_watch.check() if panic_watch is not None else None
        if event is not None:
            record['kernelPanic'] = event
            write_json(output / 'kernel-panic.json', event)
            raise RuntimeError('专用模拟器本轮发生 IO-APIC timer 内核崩溃，尚未进入应用测试；已停止等待，未自动重启或修改系统。')
    try:
        while time.monotonic() < deadline:
            check_kernel()
            attempt += 1
            _command([str(HDC), 'tconn', TARGET], output, f'connect-{attempt:03}', timeout=6)
            shell = _command([str(HDC), '-t', TARGET, 'shell', 'echo', 'HAPTEST_HARMONY_READY'],
                             output, f'shell-{attempt:03}', timeout=6)
            if shell.get('returncode') == 0 and shell['stdout'].strip() == 'HAPTEST_HARMONY_READY':
                break
            if process is not None and process.poll() is not None:
                raise RuntimeError('专用模拟器在系统就绪前退出，启动日志已保存。')
            time.sleep(2)
        else:
            raise RuntimeError('专用模拟器尚未就绪，已保存诊断；未进行业务操作，也未反复重启。')
        check_kernel()
        current = _inventory()
        write_json(output / 'inventory-after.json', current)
        verified = validate_inventory(current, deployed)
        if verified is None or verified['ProcessId'] != record['pid']:
            raise RuntimeError('连接后设备进程身份无法对应本次专用实例。')
        api = _command([str(HDC), '-t', TARGET, 'shell', 'param', 'get', 'const.ohos.apiversion'], output, 'api')
        if api.get('returncode') != 0 or api['stdout'].strip() != '21':
            raise RuntimeError('实际设备API不是已验证的21，未执行业务测试。')
        _command([str(HDC), '-t', TARGET, 'shell', 'param', 'get', 'const.product.software.version'], output, 'version')
        _command([str(HDC), '-t', TARGET, 'shell', 'power-shell', 'wakeup'], output, 'wakeup')
        home = _command([str(HDC), '-t', TARGET, 'shell', 'uitest', 'uiInput', 'keyEvent', 'Home'], output, 'home')
        if home.get('returncode') != 0 or 'No Error' not in home.get('stdout', ''):
            raise RuntimeError('屏幕尚未可操作，请在专用模拟器完成解锁后重试。')
        record.update(ready=True, api='21', verifiedAt=timestamp())
        write_json(output / 'device.json', record)
        return record
    except Exception as error:
        record.update(error=str(error), checkedAt=timestamp())
        write_json(output / 'device.json', record)
        raise
