"""One boot per device role: the toolbar package runs the frozen eight tasks, then the fault package is walked page by page.

Only emulators started here are closed, by normal close. Waits for the project's own memory thresholds; never frees memory itself.
"""
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE.with_name('project-proposal-20261208')), str(HERE.with_name('deepseek-dual-native-20261207'))]
from verify_dual import (CONTROLLER, IGNORED_SOURCE_NAMES, device_lease, phone, prepare_with_read_retry, private_phone, read, sha,
                         tree_hashes, write_json)
from resume_pc import NativeApp, unlock_pc
import owned_device as regular

ROLES = ('phone', 'tablet', '2in1')
PHYSICAL, VIRTUAL = 2200, 6144


def memory():
    script = ("$m=Get-CimInstance Win32_OperatingSystem; '{0} {1}' -f [int]($m.FreePhysicalMemory/1024),[int]($m.FreeVirtualMemory/1024)")
    out = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], capture_output=True, text=True, timeout=30, check=True)
    return tuple(map(int, out.stdout.split()))


def wait_for_memory(minutes):
    deadline, good = time.monotonic()+minutes*60, 0
    while True:
        free = memory()
        good = good+1 if free[0] >= PHYSICAL+200 and free[1] >= VIRTUAL+300 else 0
        if good == 2:
            return free
        if time.monotonic() > deadline:
            raise SystemExit(f'内存在 {minutes} 分钟内一直不足：物理 {free[0]} MiB，虚拟 {free[1]} MiB；未启动模拟器')
        time.sleep(15)


def make_runner(role, variant, target, window):
    build = read(HERE/(variant+'-build.json'))
    source, hap, bundle = Path(build['source']), Path(build['hap']), build['application']['bundle']
    assert sha(hap) == build['hapSHA256'] and tree_hashes(source, IGNORED_SOURCE_NAMES) == build['sourceHashes']
    driver = phone.load_driver()
    driver.BUNDLE, driver.TARGET = bundle, target
    driver.DATABASE_DIR = '/data/app/el2/100/database/'+bundle+'/entry/rdb'
    frozen = driver.frozen_test_hashes
    extra = (Path(__file__), HERE/(variant+'-build.json'), HERE/'fault-contract.json')
    driver.frozen_test_hashes = lambda: frozen() | {p.relative_to(ROOT).as_posix(): sha(p) for p in extra}

    class Runner(driver.HarmonyRunner):
        def command(self, *args):
            if args[0] == 'uninstall' or (args[0] == 'install' and args != ('install', str(self.hap))):
                raise ValueError('Only the exact fresh package may be installed')
            return super().command(*args)

        def setup(self):
            phone.BUNDLE = bundle
            api = self.command('shell', 'param', 'get', 'const.ohos.apiversion').strip()
            kind = self.command('shell', 'param', 'get', 'const.product.devicetype').strip()
            assert (api, kind) == ('21', role)
            if bundle in phone.bundle_list(self.command('shell', 'bm', 'dump', '-a')):
                raise ValueError('The declared fresh namespace already exists')
            marker = self.command('install', str(self.hap))
            assert re.search(r'(?i)install.*success|success.*install', marker)
            raw = self.command('shell', 'bm', 'dump', '-n', bundle)
            info = json.loads(raw[raw.index('{'):raw.rindex('}')+1])
            assert info['name'] == bundle
            self.result.update(api_version=api, device_scope={role: 'actual-native-API21'}, hap_metadata=driver.hap_metadata(self.hap),
                               installed_metadata=info)
            self.start()

        def capture(self, label):
            deadline = time.monotonic()+6
            while True:
                observed = super().capture(label)
                path = self.output/observed['evidence']
                raw = read(path.with_name('native.json'))
                if not window.status_bars_only(raw) or time.monotonic() >= deadline:
                    scoped = window.scoped_observation(raw, observed)
                    write_json(path, scoped)
                    return scoped
                time.sleep(.25)

        def walk(self):
            """Main, search, settings and a new note, once each; no business assertion."""
            self.task = 'layout-walk'
            select = driver.select_node
            try:
                self.setup()
                self.wait('page-main', self.main_ready)
                self.button('搜索')
                self.wait('page-search', lambda ev: driver.search_cards(ev) is not None)
                self.button('← 返回')
                self.wait('back-from-search', self.main_ready)
                self.button('设置')
                self.wait('page-settings', lambda ev: select(ev, {'type': 'Text', 'text': '同步设置'}) is not None)
                self.button('← 返回')
                self.wait('back-from-settings', self.main_ready)
                self.button('+ 新建笔记')
                self.wait('page-editor', self.editor_ready)
                self.result['verdict'] = 'captured'
            except Exception as error:
                self.result.update(verdict='error', harness_error=str(error), traceback=traceback.format_exc())
            finally:
                self.result['source_unchanged'] = tree_hashes(self.source, IGNORED_SOURCE_NAMES) == build['sourceHashes']
                self.persist()
            return self.result
    return Runner(source, hap, HERE/f'native-{variant}-{role}', target, True)


def boot(role, folder, application):
    if role == 'phone':
        original = private_phone.prepare_screen

        def prepare(output, app):
            prepare_with_read_retry(lambda _r, _t, out, a: original(out, a), role, private_phone.TARGET, output, app)
        return patch.object(private_phone, 'prepare_screen', prepare), \
            private_phone.single_device(role, folder, inventory_parser=phone.bundle_list, application=application)
    original = regular.prepare_screen

    def prepare(name, endpoint, output, app):
        prepare_with_read_retry(original, name, endpoint, output, app)
        if name == '2in1':
            readiness = output/'desktop-readiness'
            readiness.mkdir()
            unlock_pc(NativeApp(name, endpoint, app, readiness))
    return patch.object(regular, 'prepare_screen', prepare), \
        regular.single_device(role, folder, inventory_parser=phone.bundle_list, application=application)


def run(role, variants, suffix=''):
    if shutil.disk_usage(HERE).free < 12*1024**3:
        raise SystemExit('磁盘空间不足 12 GB')
    spec = importlib.util.spec_from_file_location('layout_window_scope', CONTROLLER/'verify_candidate.py')
    window = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(window)
    free = wait_for_memory(60)
    print(role, '可用内存', free, flush=True)
    folder = HERE/f'device-{role}{suffix}'
    hook, device = boot(role, folder, read(HERE/(variants[0]+'-build.json'))['application'])
    summary = {}
    with hook, device_lease(), device as guest:
        assert guest['reused'] is False
        for variant in variants:
            runner = make_runner(role, variant, guest['target'], window)
            result = runner.run() if variant == 'toolbar' else runner.walk()
            summary[variant] = dict(verdict=result['verdict'], error=result.get('harness_error'), hap=result['hap_sha256'],
                                    checks={c['id']: c['status'] for c in result['checks']}, captures=len(result['observations']))
            print(role, variant, json.dumps(summary[variant], ensure_ascii=False), flush=True)
    assert read(folder/'closed.json')['closed']
    write_json(HERE/f'summary-{role}{suffix}.json', dict(role=role, freeMemoryMiB=free, closed=True, variants=summary))


if __name__ == '__main__':
    roles = sys.argv[1].split(',')
    chosen = sys.argv[2].split(',') if len(sys.argv) > 2 else ['faults', 'toolbar']
    for item in roles:
        assert item in ROLES
        run(item, chosen, sys.argv[3] if len(sys.argv) > 3 else '')
