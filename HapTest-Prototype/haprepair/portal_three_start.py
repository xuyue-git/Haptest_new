"""Launch only missing configured Harmony guests; keep every guest running."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import time

from .evidence import timestamp, write_json
from .portal_device import EMULATOR, HDC, _path
from .portal_three import _command, discover_devices

DEPLOYED = Path.home() / 'AppData/Local/Huawei/Emulator/deployed'
IMAGES = Path.home() / 'AppData/Local/Huawei/Sdk'
PROFILES = {'phone': ('Mate 70 Pro', 15551), 'tablet': ('HapTest_Tablet_API21', 15553),
            '2in1': ('HapTest_PC_API21', 15555)}
LEGACY_PORTS = {'phone': 5555, 'tablet': 5557, '2in1': 5559}


def _matches(process: dict, name: str, deployed: Path) -> bool:
    if _path(process.get('ExecutablePath') or '') != _path(str(EMULATOR)):
        return False
    try:
        args = [part.strip('"') for part in shlex.split(process.get('CommandLine') or '', posix=False)]
        return (args.count('-hvd') == args.count('-path') == 1
                and args[args.index('-hvd') + 1] == name
                and _path(args[args.index('-path') + 1]) == _path(str(deployed)))
    except (ValueError, IndexError):
        return False


def plan_startups(inventory: dict, deployed: Path = DEPLOYED, *, roles=None) -> dict:
    roles = tuple(PROFILES) if roles is None else tuple(roles)
    if not roles or len(set(roles)) != len(roles) or not set(roles).issubset(PROFILES):
        raise ValueError('Invalid startup roles')
    plan = {}
    for role in roles:
        name, port = PROFILES[role]
        folder = deployed / name
        values = dict(line.split('=', 1) for line in (folder / 'config.ini').read_text(encoding='utf-8-sig').splitlines() if '=' in line)
        if (values.get('name') != name or values.get('deviceType') != role or values.get('hmApiVersion') != '21'
                or Path(values.get('hvd.path', '')).resolve() != folder.resolve()):
            raise RuntimeError(f'{role} 配置身份不符，未改写配置或启动设备。')
        processes = [p for p in inventory.get('processes', []) if _matches(p, name, deployed)]
        if len(processes) > 1:
            raise RuntimeError(f'{role} 配置进程重复，未自动重启。')
        process = processes[0] if processes else None
        # DevEco's default, manually launched guests can still expose their old ports.
        if process is not None:
            legacy = LEGACY_PORTS[role]
            legacy_owners = {int(p['OwningProcess']) for p in inventory.get('ports', []) if int(p['LocalPort']) == legacy}
            if legacy_owners == {process['ProcessId']}:
                port = legacy
        owners = {int(p['OwningProcess']) for p in inventory.get('ports', []) if int(p['LocalPort']) == port}
        if owners and (process is None or owners != {process['ProcessId']}):
            raise RuntimeError(f'{port} 端口被其他进程占用，未停止任何进程。')
        raw_ram = values.get('hw.ramSize', '')
        ram = int(raw_ram) if raw_ram.isdigit() and int(raw_ram) > 0 else None
        if process is None and ram is None:
            raise RuntimeError(f'{role} 配置缺少有效 hw.ramSize 内存值，未启动设备。')
        plan[role] = {'profile': name, 'target': f'127.0.0.1:{port}', 'port': port,
                      'ramMiB': ram, 'reused': process is not None, 'pid': process['ProcessId'] if process else None}
    return plan


def _inventory() -> dict:
    script = """[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new()
$threeProcesses=@(Get-CimInstance Win32_Process -Filter "Name='Emulator.exe'" | Select-Object ProcessId,ExecutablePath,CommandLine)
$threePorts=@(Get-NetTCPConnection -LocalPort 5555,5557,5559,15551,15553,15555 -State Listen -ErrorAction SilentlyContinue | Select-Object LocalPort,OwningProcess)
$threeMemory=Get-CimInstance Win32_OperatingSystem
@{processes=$threeProcesses;ports=$threePorts;freePhysicalMiB=($threeMemory.FreePhysicalMemory / 1024);freeVirtualMiB=($threeMemory.FreeVirtualMemory / 1024)} | ConvertTo-Json -Depth 5 -Compress
"""
    result = subprocess.run(['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, timeout=30, encoding='utf-8', errors='replace')
    if result.returncode:
        raise RuntimeError('无法核实三端配置进程与端口，未启动设备。')
    return json.loads(result.stdout.lstrip('\ufeff'))


def memory_admission(inventory: dict, plan: dict) -> dict:
    """Conservative admission budget, not measured emulator resident memory."""
    missing = [row for row in plan.values() if not row['reused']]
    overhead = 2048
    if any(type(row.get('ramMiB')) is not int or row['ramMiB'] <= 0 for row in missing):
        raise RuntimeError('缺少有效模拟器配置内存，未启动设备。')
    required = sum(row['ramMiB'] + overhead for row in missing)
    record = dict(requiredMiB=required, overheadPerGuestMiB=overhead,
                  freePhysicalMiB=inventory.get('freePhysicalMiB'), freeVirtualMiB=inventory.get('freeVirtualMiB'),
                  policy='保守准入预算：待启动设备配置 RAM 加每台 2048 MiB 余量；不是实测模拟器 RSS。')
    if not missing: return record
    import math
    if any(type(record[key]) not in (int, float) or not math.isfinite(record[key]) or record[key] < 0
           for key in ('freePhysicalMiB', 'freeVirtualMiB')):
        raise RuntimeError(f'无法核实可用物理/虚拟内存；所需保守预算 {required} MiB，未启动设备。')
    if record['freeVirtualMiB'] < required:
        raise RuntimeError(f"内存不足：可用物理 {record['freePhysicalMiB']} MiB，可用虚拟 {record['freeVirtualMiB']} MiB，所需保守预算 {required} MiB（每台额外 {overhead} MiB，非实测 RSS）；未启动设备。")
    return record


def ensure_devices(output: Path, *, roles=None, owned_children=None) -> dict:
    if os.name != 'nt' or not EMULATOR.is_file() or not HDC.is_file():
        raise RuntimeError('三端自动启动需要当前Windows上的已配置DevEco工具。')
    output.mkdir(parents=True, exist_ok=False)
    record = {'startedAt': timestamp(), 'ready': False, 'devices': {}, 'autoStartSupported': True,
              'policy': 'reuse running configured guests; launch missing guests visibly; never reset or stop'}
    children = {} if owned_children is None else owned_children
    try:
        inventory = _inventory()
        write_json(output / 'inventory-before.json', inventory)
        plan = plan_startups(inventory) if roles is None else plan_startups(inventory, roles=roles)
        record['devices'] = plan
        record['memoryAdmission'] = memory_admission(inventory, plan)
        for role, device in plan.items():
            if device['reused']:
                continue
            argv = [str(EMULATOR), '-hvd', device['profile'], '-path', str(DEPLOYED),
                    '-imageRoot', str(IMAGES), '-hdcport', str(device['port'])]
            # ponytail: native Emulator.exe already opens its own visible window.
            with (output / (role + '-stdout.log')).open('wb') as stdout, (output / (role + '-stderr.log')).open('wb') as stderr:
                child = subprocess.Popen(argv, cwd=EMULATOR.parent, stdout=stdout, stderr=stderr)
            children[role] = child
            device.update(pid=child.pid, argv=argv)
            write_json(output / 'startup.json', record)
        deadline, attempt = time.monotonic() + 180, 0
        while True:
            attempt += 1
            listed = _command([str(HDC), 'list', 'targets'], output, f'{attempt:03}-targets')
            connected = set(listed.get('stdout', '').splitlines())
            if listed.get('returncode') == 0 and all(p['target'] in connected for p in plan.values()):
                ready = True
                for role, device in plan.items():
                    api = _command([str(HDC), '-t', device['target'], 'shell', 'param', 'get', 'const.ohos.apiversion'],
                                   output, f'{attempt:03}-{role}-ready')
                    value = api.get('stdout', '').strip()
                    if api.get('returncode') == 0 and value.isdigit() and value != '21':
                        raise RuntimeError(f'{role} 实际API不是21，未进入业务测试。')
                    ready = ready and api.get('returncode') == 0 and value == '21'
                if ready:
                    break
            for role, child in children.items():
                if child.poll() is not None:
                    raise RuntimeError(f'{role} 模拟器启动后退出；保留日志，未反复重启。')
            if time.monotonic() >= deadline:
                raise RuntimeError('三端连接等待超时；已启动的窗口保留，未进入业务测试。')
            for role, device in plan.items():
                if device['target'] not in connected:
                    _command([str(HDC), 'tconn', device['target']], output, f'{attempt:03}-{role}-connect')
            time.sleep(2)
        current = _inventory()
        write_json(output / 'inventory-after.json', current)
        verified = plan_startups(current) if roles is None else plan_startups(current, roles=roles)
        if any(verified[role]['pid'] != plan[role]['pid'] for role in plan):
            raise RuntimeError('三端连接后的进程身份已变化，未执行业务测试。')
        options = {} if roles is None else {'roles': tuple(roles)}
        devices = discover_devices(output / 'verified', allowed_targets={row['target'] for row in plan.values()}, **options)
        if any(devices[role]['target'] != plan[role]['target'] for role in plan):
            raise RuntimeError('HDC实际类型与配置目标不符，未执行业务测试。')
        for role, device in devices.items():
            device.update(reused=plan[role]['reused'], profile=plan[role]['profile'], pid=plan[role]['pid'])
        record.update(ready=True, devices=devices)
        return devices
    except Exception as error:
        record['error'] = str(error)
        raise
    finally:
        record['finishedAt'] = timestamp()
        write_json(output / 'startup.json', record)
