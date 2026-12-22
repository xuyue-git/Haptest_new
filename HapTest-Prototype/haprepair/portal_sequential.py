"""One owned guest at a time; collect only real, common safe UI paths."""
from contextlib import contextmanager
import copy
import hashlib
import json
import subprocess

from . import portal_three_start as startup
from .consistency_discovery import inspect_ui, navigation_candidates
from .evidence import timestamp, write_json

ROLES = ('phone', 'tablet', '2in1')


def _creation_ticks(child):
    """Read creation time from our retained Popen handle, never a bare old PID."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    values = [wintypes.FILETIME() for _ in range(4)]
    if not kernel.GetProcessTimes(int(child._handle), *(ctypes.byref(value) for value in values)):
        raise ctypes.WinError(ctypes.get_last_error())
    return values[0].dwHighDateTime << 32 | values[0].dwLowDateTime


def close_owned(role, child, output):
    """Request normal close. Never force-kill, reset or close a reused guest."""
    record = dict(role=role, pid=child.pid, startedAt=timestamp(), closed=False)
    try:
        if child.poll() is not None:
            record.update(closed=True, alreadyExited=True)
            return record
        inventory = startup._inventory()
        write_json(output / 'inventory-before-close.json', inventory)
        name, port = startup.PROFILES[role]
        matches = [p for p in inventory.get('processes', [])
                   if p.get('ProcessId') == child.pid and startup._matches(p, name, startup.DEPLOYED)]
        owners = {int(p['OwningProcess']) for p in inventory.get('ports', []) if int(p['LocalPort']) == port}
        if len(matches) != 1 or (owners and owners != {child.pid}):
            raise RuntimeError('顺序实例身份或端口已变化；未关闭任何其他进程。')
        birth = _creation_ticks(child)
        record['creationFileTime'] = birth
        executable = str(startup.EMULATOR).replace("'", "''")
        script = f"""$ErrorActionPreference='Stop'
$guestProcess=Get-Process -Id {child.pid}
if ($guestProcess.Path -ne '{executable}' -or $guestProcess.StartTime.ToFileTimeUtc() -ne {birth}) {{ throw 'GUEST_IDENTITY_CHANGED' }}
if (!$guestProcess.CloseMainWindow()) {{ throw 'GUEST_NORMAL_CLOSE_REFUSED' }}
if (!$guestProcess.WaitForExit(30000)) {{ throw 'GUEST_NORMAL_CLOSE_TIMEOUT' }}
"""
        result = subprocess.run(['powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-Command',script],
                                capture_output=True, encoding='utf-8', errors='replace', timeout=40)
        record.update(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
        if result.returncode:
            raise RuntimeError('模拟器未完成正常关闭；已保留实例，不强杀，不启动下一台。')
        child.wait(timeout=5)
        after = startup._inventory()
        write_json(output / 'inventory-after-close.json', after)
        if any(int(p['LocalPort']) == port for p in after.get('ports', [])):
            raise RuntimeError('关闭后设备端口仍被占用，未启动下一台。')
        record['closed'] = True
        return record
    except Exception as error:
        record['error'] = str(error)
        raise
    finally:
        record['finishedAt'] = timestamp()
        write_json(output / 'closed.json', record)


@contextmanager
def single_device(role, output):
    if role not in ROLES:
        raise ValueError('Unknown sequential role')
    existing = startup.plan_startups(startup._inventory())
    if any(device['reused'] for device in existing.values()):
        raise RuntimeError('逐台模式需要先关闭这三种配置中已运行的实例；不会关闭或接管手动启动的设备。')
    children = {}
    try:
        devices = startup.ensure_devices(output, roles=(role,), owned_children=children)
        if devices[role].get('reused') or role not in children:
            raise RuntimeError('无法证明当前实例由本轮启动；不会自动关闭或继续采集。')
        current = startup.plan_startups(startup._inventory())
        if any(device['reused'] for other,device in current.items() if other != role):
            raise RuntimeError('采集中检测到另外的已运行配置；保留手动实例，停止逐台采集。')
        yield devices[role]
    finally:
        if role in children:
            close_owned(role, children[role], output)


def collect(apps, hap, initial_points, session, observe, coverage, *, max_points=6, max_depth=2,
            replay=False, progress=None):
    """Probe batches across all roles before expanding a shared safe path.

    ponytail: bounded breadth-first batches may cold-boot again at the next depth;
    this preserves common-action safety instead of inventing other-device data.
    """
    pending, roots, identities, visited = copy.deepcopy(initial_points), {}, {}, set()
    completed, batch_number = 0, 0
    while pending and completed < max_points:
        batch, batch_number = [], batch_number + 1
        while pending and len(batch) < max_points - completed:
            point = pending.pop(0)
            key = json.dumps(point['path'], sort_keys=True, ensure_ascii=False)
            if key not in visited:
                visited.add(key)
                batch.append(point)
        if not batch:
            continue
        observations = {point['id']: {} for point in batch}
        for role in ROLES:
            if progress:
                progress(role, batch_number, 'starting')
            app = apps[role]
            with session(role, batch_number) as device:
                if device['target'] != app.target:
                    raise RuntimeError('Sequential target identity changed')
                identity = dict(target=app.target,
                    api=app.command('shell','param','get','const.ohos.apiversion').strip(),
                    deviceType=app.command('shell','param','get','const.product.devicetype').strip())
                if identity['api'] != '21' or identity['deviceType'] != role or (role in identities and identity != identities[role]):
                    raise RuntimeError('Sequential API21/device identity mismatch')
                identities[role] = identity
                origin = app.install(hap) if role not in roots else app.launch(restart=True)
                if role in roots and inspect_ui(origin)['fingerprint'] != inspect_ui(roots[role])['fingerprint']:
                    raise RuntimeError('Sequential origin state changed; review data/time before comparing')
                roots.setdefault(role, origin)
                for point in batch:
                    current = origin
                    if point['path']:
                        current = app.launch(restart=True)
                        if inspect_ui(current)['fingerprint'] != inspect_ui(roots[role])['fingerprint']:
                            raise RuntimeError('Sequential launch did not restore the observed origin')
                        for action in point['path']:
                            allowed = navigation_candidates({role:current}, required_roles={role})['actions']
                            expected = dict(action, by_role={role:action['by_role'][role]})
                            if expected not in allowed:
                                raise RuntimeError('Frozen navigation is not a currently observed safe role action')
                            current = app.tap(action['by_role'][role], action['label'])
                    observations[point['id']][role] = current
            if progress:
                progress(role, batch_number, 'closed')
        for point in batch:
            actual = observations[point['id']]
            observe(point, actual)
            completed += 1
            if any(inspect_ui(value)['errors'] for value in actual.values()):
                coverage['unexplored'].append(dict(checkpoint=point['id'], reason='incomplete actual evidence; no further navigation'))
                continue
            candidates = navigation_candidates(actual)
            coverage['unexplored'].extend(dict(item, checkpoint=point['id']) for item in candidates['skipped'])
            if not replay and len(point['path']) < max_depth:
                for action in candidates['actions']:
                    path = point['path'] + [action]
                    pending.append(dict(id=hashlib.sha256(json.dumps(path,sort_keys=True).encode()).hexdigest()[:16],
                                        label=' / '.join(a['label'] for a in path), path=path))
            elif not replay:
                coverage['unexplored'].extend(dict(checkpoint=point['id'],label=a['label'],reason='depth bound') for a in candidates['actions'])
    if pending:
        coverage['unexplored'].extend(dict(label=p['label'],reason='checkpoint bound') for p in pending)
    return identities
