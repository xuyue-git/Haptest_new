"""Device side of the layout repair loop for the Joplin case: isolated builds and the three project emulators, one at a time.

detect <run>               test the unedited application and write the exact first request; no model call
replay <run> <reply>...    the same run with saved replies instead of the network, to check the chain without any cost
run <run>                  needs approval.json of that run; the API key is read from standard input and kept in memory only
A stopped run continues with the same command. Finished steps, saved replies and counted requests are never repeated.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT/'out/layout-repair-loop'
sys.path[:0] = [str(ROOT), str(ROOT/'scripts')]
from PIL import Image
from haprepair import layout_spacing
from haprepair.evidence import timestamp
from haprepair.layout_consistency import ROLES, compare_layout, inspect_layout
from haprepair.layout_repair_loop import (MAX_BODY, MAX_EDITS, MAX_OUTPUT, MAX_REQUESTS, ApprovedModel, Loop, compose, digest, known_findings, read, save)
from haprepair.layout_report import compare_labels, inspect_labels
from haprepair.portal_device import device_lease
from layout_corpus import CORPORA, aligned

BASE = ROOT/'out/deepseek-dual-native-20261207/build.json'          # both earlier functional repairs, toolbar untouched
BOOTS = 3
ACCEPTANCE = ['三端编辑页的全部工具栏按钮不用滑动就完整可见', '平板和电脑上保持一行', '原来有间距的按钮没有紧贴在一起（间距大于 2 像素）',
              '没有出现修改前不存在的布局异常或按钮文字缺失', '三端各八项功能测试全部通过', '每个按钮的顺序、文字、大小、颜色和动作不变']

JUDGES = ('haprepair/layout_repair_loop.py', 'haprepair/layout_consistency.py', 'haprepair/layout_report.py', 'haprepair/layout_spacing.py', 'scripts/layout_repair_run.py')


# ---- measuring -------------------------------------------------------------------------------------------------------
def measure(folders, bundle):
    """Geometry, painted labels and button gaps of every page the three devices share."""
    pages = []
    for label, files in aligned(folders):
        screens, labels, spacing = {}, {}, {}
        try:
            for role, path in files.items():
                raw = read(path)
                screen = screens[role] = inspect_layout(raw, bundle)
                spacing[role] = layout_spacing.inspect_spacing(raw, screen)
                try:
                    with Image.open(path.with_name('native.png')) as opened:
                        labels[role] = inspect_labels(opened.convert('RGB').transpose(Image.Transpose.FLIP_TOP_BOTTOM), raw, screen)
                except ValueError:
                    labels[role] = []
        except ValueError:
            continue                                                      # a transition frame without one application window
        pages.append(dict(label=label, keyboard={r: bool(screens[r]['keyboard']) for r in ROLES},
                          subjects={r: [{k: s[k] for k in ('label', 'type', 'state', 'hidden_px', 'findings', 'box', 'laid_out')}
                                        for s in screens[r]['subjects']] for r in ROLES},
                          checks=compare_layout(label, screens) + compare_labels(label, labels) + layout_spacing.compare_spacing(label, spacing)))
    if not pages:
        raise ValueError('三端没有可对齐的页面')
    return pages


# ---- building and testing --------------------------------------------------------------------------------------------
class Joplin:
    def __init__(self, folder):
        sys.path[:0] = [str(ROOT/'out/layout-native-20261217'), str(ROOT/'out/deepseek-toolbar-20261218')]
        import build_variants
        import run_devices
        import steady_timer
        from haprepair.portal_device import EMULATOR, HDC
        steady_timer.install(EMULATOR)
        self.folder, self.tools, self.devices, self.hdc = folder, build_variants, run_devices, str(HDC)
        self.name = 'loop'+re.sub(r'[^a-z0-9]', '', folder.name.lower())
        spec = run_devices.importlib.util.spec_from_file_location('layout_window_scope', run_devices.CONTROLLER/'verify_candidate.py')
        self.window = run_devices.importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.window)

    def build(self, number, source, patch):
        path = self.folder/f'package-{number}.json'
        if path.is_file():
            return read(path)
        t, target = self.tools, Path.home()/f'HapTestL{self.name[4:]}r{number}'
        if target.exists():
            raise ValueError('构建目录已存在，没有覆盖：'+str(target))
        t.copy_source(Path(source), target)
        manifest = target/t.APP_SCOPE
        bundle, text = f'cn.lancenas.joplinhap.{self.name}r{number}', manifest.read_bytes()
        former = re.findall(rb'"bundleName"\s*:\s*"([^"]+)"', text)
        assert len(former) == 1 and text.count(former[0]) == 1
        manifest.write_bytes(text.replace(former[0], bundle.encode()))
        for item in patch['files'] if patch else []:
            file = target/item['path']
            assert t.sha(file) == item['before_sha256']
            file.write_bytes(item['content'].encode('utf-8'))
            assert t.sha(file) == item['after_sha256']
        expected, tools, log = t.tree_hashes(target, t.IGNORED_SOURCE_NAMES), read(ROOT/'out/harmony-app-qualification-20261018/toolchain.json'), self.folder/f'package-{number}.log'
        with log.open('xb') as stream:
            code = subprocess.run(tools['command'], cwd=target, env=dict(os.environ, **tools['session_environment']), stdout=stream, stderr=subprocess.STDOUT, timeout=600).returncode
        output = log.read_bytes()
        if code or b'BUILD SUCCESSFUL' not in output:
            lines = [line for line in output.decode('utf-8', 'replace').splitlines() if 'ERROR' in line or 'error' in line.lower()[:40]]
            if not any('ArkTS' in line or '.ets' in line for line in lines):
                raise RuntimeError('编译失败，而且不是源码错误，见 '+log.name)
            plain = re.sub(r'\x1b\[[0-9;]*m', '', '\n'.join(lines))
            return save(path, dict(ok=False, source=str(target), log=re.sub(r'[A-Za-z]:[\\/][^\s:]*[\\/]', '', plain)))   # no local paths leave this computer
        assert t.tree_hashes(target, t.IGNORED_SOURCE_NAMES) == expected
        app = t.inspect_project(target)
        hap = t.select_hap(target, app)
        assert t.read_hap(hap)['bundle'] == app['bundle'] == bundle
        return save(path, dict(ok=True, source=str(target), sourceHashes=expected, hap=str(hap), hapSHA256=t.sha(hap), application=app, log=''))

    def runner(self, role, package, target, output, record):
        base, bundle = self.devices, package['application']['bundle']
        driver = base.phone.load_driver()
        driver.BUNDLE, driver.TARGET = bundle, target
        driver.DATABASE_DIR = '/data/app/el2/100/database/'+bundle+'/entry/rdb'
        frozen, extra = driver.frozen_test_hashes, (Path(__file__).resolve(), record)
        driver.frozen_test_hashes = lambda: frozen() | {p.relative_to(ROOT).as_posix(): base.sha(p) for p in extra}
        window, select = self.window, driver.select_node

        class Runner(driver.HarmonyRunner):
            def command(self, *args):
                if args[0] == 'uninstall' or (args[0] == 'install' and args != ('install', str(self.hap))):
                    raise ValueError('Only the exact fresh package may be installed')
                return super().command(*args)

            def setup(self):
                base.phone.BUNDLE = bundle
                api = self.command('shell', 'param', 'get', 'const.ohos.apiversion').strip()
                kind = self.command('shell', 'param', 'get', 'const.product.devicetype').strip()
                assert (api, kind) == ('21', role)
                if bundle in base.phone.bundle_list(self.command('shell', 'bm', 'dump', '-a')):
                    raise ValueError('The declared fresh namespace already exists')
                assert re.search(r'(?i)install.*success|success.*install', self.command('install', str(self.hap)))
                raw = self.command('shell', 'bm', 'dump', '-n', bundle)
                info = json.loads(raw[raw.index('{'):raw.rindex('}')+1])
                assert info['name'] == bundle
                self.result.update(api_version=api, device_scope={role: 'actual-native-API21'}, hap_metadata=driver.hap_metadata(self.hap), installed_metadata=info)
                self.start()

            def capture(self, label):
                deadline = time.monotonic()+6
                while True:
                    observed = super().capture(label)
                    path = self.output/observed['evidence']
                    raw = base.read(path.with_name('native.json'))
                    if not window.status_bars_only(raw) or time.monotonic() >= deadline:
                        scoped = window.scoped_observation(raw, observed)
                        base.write_json(path, scoped)
                        return scoped
                    time.sleep(.25)

            def walk(self):
                """Main, search, settings and a new note, once each; no business assertion."""
                self.task = 'layout-walk'
                try:
                    self.setup()
                    self.wait('page-main', self.main_ready)
                    for text, label, ready in (('搜索', 'search', lambda ev: driver.search_cards(ev) is not None),
                                               ('设置', 'settings', lambda ev: select(ev, {'type': 'Text', 'text': '同步设置'}) is not None)):
                        self.button(text)
                        self.wait('page-'+label, ready)
                        self.button('← 返回')
                        self.wait('back-from-'+label, self.main_ready)
                    self.button('+ 新建笔记')
                    self.wait('page-editor', self.editor_ready)
                    self.result['verdict'] = 'captured'
                except Exception as error:
                    self.result.update(verdict='error', harness_error=str(error), traceback=traceback.format_exc())
                finally:
                    self.result['source_unchanged'] = base.tree_hashes(self.source, base.IGNORED_SOURCE_NAMES) == package['sourceHashes']
                    self.persist()
                return self.result
        return Runner(Path(package['source']), Path(package['hap']), output, target, True)

    def ready(self, pause=time.sleep):
        """Outside the retries: a full disk, missing memory or another program on the emulator ports is for the user to solve."""
        if self.devices.shutil.disk_usage(self.folder).free < 12*1024**3:
            raise RuntimeError('磁盘空间不足 12 GB，没有启动模拟器')
        self.devices.wait_for_memory(60)
        for _ in range(6):                                                 # an emulator that was just closed needs a moment
            inventory = self.devices.regular.startup._inventory()
            if not inventory['processes'] and not inventory['ports']:
                return
            pause(10)
        ports = '、'.join(str(p['LocalPort']) for p in inventory['ports'])
        raise RuntimeError(f'另一个模拟器或程序占用着端口 {ports}，没有启动模拟器。请关闭其他安卓或鸿蒙模拟器（例如 BlueStacks），然后继续')

    def device(self, number, stage, role):
        """One role, at most three starts. Only an emulator or tool failure is retried; a wrong application result never is."""
        base, record = self.devices, self.folder/f'package-{number}.json'
        package, good = read(record), ('captured',) if stage == 'walk' else ('passed', 'failed')
        failure = ''
        for boot in range(1, 100):
            output = self.folder/f'native-{stage}-{number}-{role}-{boot}'
            if (output/'report.json').is_file() and read(output/'report.json')['verdict'] in good:
                return output
            guest_folder = self.folder/f'device-{stage}-{number}-{role}-{boot}'
            if guest_folder.exists():
                continue
            if failure and boot > getattr(self, 'first', 1)+BOOTS-1:
                raise RuntimeError(f'{role} 模拟器连续 {BOOTS} 次没有跑完，已停止：{failure}')
            if not failure:
                self.first = boot
            print(f'{timestamp()} {stage} {number} {role} start {boot}', flush=True)
            self.ready()
            try:
                hook, device = base.boot(role, guest_folder, package['application'])
                with hook, base.device_lease(), device as guest:
                    assert guest['reused'] is False
                    call = lambda *a: subprocess.run([self.hdc, '-t', guest['target'], *a], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60).stdout
                    bundle = package['application']['bundle']
                    if bundle in call('shell', 'bm', 'dump', '-a'):
                        call('uninstall', bundle)                          # this run's own package from an earlier stage
                    runner = self.runner(role, package, guest['target'], output, record)
                    result = runner.walk() if stage == 'walk' else runner.run()
                    call('uninstall', bundle)
                if result['verdict'] in good:
                    return output
                failure = result.get('harness_error') or next((c.get('error') or '' for c in result['checks'] if c['status'] == 'error'), result['verdict'])
            except (Exception, SystemExit) as error:
                failure = f'{type(error).__name__}: {error}'
            print(f'{timestamp()} {stage} {number} {role} failed: {str(failure)[:300]}', flush=True)

    def pages(self, number, stage):
        path = self.folder/f'pages-{stage}-{number}.json'
        outputs = {role: self.device(number, stage, role) for role in ROLES}
        if not path.is_file():
            save(path, measure({r: o.relative_to(ROOT/'out').as_posix() for r, o in outputs.items()}, read(self.folder/f'package-{number}.json')['application']['bundle']))
        return read(path), outputs

    def known(self):
        """The same source was already tested with the eight tasks on 2026-12-07; its findings are not caused by an edit."""
        bundle, *folders = CORPORA['dual-repair']
        return known_findings(measure(dict(zip(ROLES, folders)), bundle))

    def walk(self, number):
        return self.pages(number, 'walk')[0]

    def tasks(self, number):
        pages, outputs = self.pages(number, 'tasks')
        failed = [f'{role} {c["id"]}' for role, o in outputs.items() for c in read(o/'report.json')['checks'] if c['status'] != 'passed']
        return dict(pages=pages, failed=failed)


class SavedReplies(ApprovedModel):
    """Saved answers in place of the network."""
    def __init__(self, folder, approval, replies):
        super().__init__(folder, approval)
        self.replies = replies
        self.configure(dict(apiKey='offline-replay-no-network'))

    def _request(self, settings, body, attempt=None):
        number = self.used()+1
        save(self.folder/f'request-{number}.json', dict(at=timestamp(), bodySHA256=digest(body), replay=str(self.replies[number-1])))
        return read(self.replies[number-1])


# ---- commands --------------------------------------------------------------------------------------------------------
def source():
    build = read(BASE)
    import build_variants as t
    assert t.tree_hashes(Path(build['source']), t.IGNORED_SOURCE_NAMES) == build['sourceHashes']
    return Path(build['source'])


def detect(folder):
    folder.mkdir(parents=True, exist_ok=True)
    joplin, model = Joplin(folder), ApprovedModel(folder, {})
    work = Loop(folder, source(), None, joplin.build, joplin.walk, joplin.tasks, joplin.known)
    base = work.detect()
    body = model.body(compose(source(), base['file'], base['ranges'], base['report']))
    if not (folder/'plan.json').is_file():
        save(folder/'first-request.json', body)
        save(folder/'plan.json', dict(endpoint=model.public()['endpoint'], model=body['model'], maxRequests=MAX_REQUESTS, maxOutputTokens=MAX_OUTPUT,
             maxBodyBytes=MAX_BODY, maxEdits=MAX_EDITS, images=0, firstBodySHA256=digest(body), firstBodyBytes=len(json.dumps(body, ensure_ascii=False).encode()),
             sourceFile=base['file'], acceptance=ACCEPTANCE, at=timestamp(),
             judgedBy={p: joplin.tools.sha(ROOT/p) for p in JUDGES}))
        work.tell('ready', '检测完成，等待批准，还没有发送请求')
    return read(folder/'plan.json')


def loop(folder, model):
    joplin = Joplin(folder)
    return Loop(folder, source(), model, joplin.build, joplin.walk, joplin.tasks).run()


def approval_of(folder):
    """The approval must repeat the plan it was given for."""
    plan, approval = read(folder/'plan.json'), read(folder/'approval.json')
    if any(approval.get(k) != plan[k] for k in ('endpoint', 'model', 'maxOutputTokens', 'firstBodySHA256')):
        raise ValueError('批准内容与计划不符')
    return approval


@contextmanager
def only_one(folder):
    """One process per run. The workbench page takes the same lock for a moment whenever it looks, so try for a few seconds."""
    for attempt in range(20):
        lease = device_lease(folder/'.worker.lock')
        try:
            lease.__enter__()
            break
        except RuntimeError:
            if attempt == 19:
                raise
            time.sleep(.2)
    try:
        yield
    finally:
        lease.__exit__(None, None, None)


def main(command, run, *replies):
    if not re.fullmatch(r'[a-z0-9]{4,16}', run):
        raise SystemExit('运行编号只能是 4 到 16 位小写字母或数字')
    folder = RUNS/run
    with only_one(folder):
        execute(command, folder, *replies)


def execute(command, folder, *replies):
    (folder/'stopped.json').unlink(missing_ok=True)
    try:
        if command == 'detect':
            result = detect(folder)
        elif command == 'replay':
            plan = read(folder/'plan.json')
            result = loop(folder, SavedReplies(folder, dict(plan, authorized=True, maxRequests=len(replies)), [Path(r).resolve() for r in replies]))
        elif command == 'run':
            model = ApprovedModel(folder, approval_of(folder))
            model.configure(dict(apiKey=sys.stdin.readline().strip()))
            result = loop(folder, model)
            model.configure(dict(clearKey=True))
        else:
            raise SystemExit(__doc__)
    except (Exception, SystemExit) as error:
        (folder/'stopped.json').write_text(json.dumps(dict(at=timestamp(), error=f'{type(error).__name__}: {error}'[:600]), ensure_ascii=False), encoding='utf-8')
        raise
    print(json.dumps(result, ensure_ascii=False, indent=1), flush=True)


if __name__ == '__main__':
    main(*sys.argv[1:])
