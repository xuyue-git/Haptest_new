"""Run the established phone business contract on the two remaining device roles."""
from collections import Counter
from datetime import datetime
import time
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PHONE = HERE.with_name('mate70-native-20261202')
PRIOR = HERE.with_name('candidate-device-regression-20261202-retry')
SNAPSHOT = HERE.with_name('candidate-tablet-resume-20261202') / 'native-tablet/database-01-52767261/database-observation.json'
sys.path.insert(0, str(PHONE))
sys.path.insert(0, str(ROOT))
import native_functional as phone

from haprepair.evidence import write_json
from haprepair.native_scope import scope_application
from haprepair.portal_device import device_lease
from owned_device import CONFIG_SHA256, single_device, startup


def scoped_observation(raw, evidence):
    scoped = scope_application(raw, evidence, phone.BUNDLE)
    if not scoped['window_focused'] or not scoped['nodes']:
        raise ValueError('The exact isolated app window was not focused; preserve the observed screen')
    # The existing runner uses these system nodes only to dismiss an observed keyboard.
    windows = raw.get('children', [])
    system_prefixes = tuple(f'root/{i}/' for i, row in enumerate(windows)
                            if row.get('attributes', {}).get('bundleName') in
                            ('com.huawei.hmos.inputmethod', 'com.ohos.sceneboard'))
    for node in evidence['nodes']:
        key = node.get('key', '')
        if (key in ('CanvasKeyboard', 'inputMethodPanel') or key.startswith('keyboardPanel')) and (
                node.get('path', '') + '/').startswith(system_prefixes):
            scoped['nodes'].append(node)
    return scoped


def qualified_candidate():
    source, hap = phone.verify_built('candidate')
    report = phone.read(PHONE / 'native-candidate-ready/report.json')
    device = phone.read(PHONE / 'device-baseline-ready/startup.json')
    closure = phone.read(PHONE / 'device-baseline-ready/closed.json')
    if (phone.digest(hap) != report['hap_sha256'] or report.get('verdict') != 'passed'
            or not device['ready'] or not closure['closed'] or device['pid'] != closure['pid']
            or not report['source_unchanged'] or not report['tests_unchanged']):
        raise ValueError('The phone acceptance no longer binds this exact candidate')
    if (len(report['checks']) != 8 or not all(c['status'] == 'passed' for c in report['checks'])
            or not {'phone','tablet','2in1'} <= set(phone.read(PHONE / 'candidate-build.json')['application']['deviceTypes'])):
        raise ValueError('The complete phone acceptance or package device support is missing')
    return source, hap, phone.read(PHONE / 'candidate-build.json')['application']



def status_bars_only(raw):
    windows = [row.get('attributes', {}) for row in raw.get('children', [])]
    return bool(windows) and all(row.get('bundleName') == 'com.ohos.sceneboard' and
        row.get('type') == 'WindowScene' and row.get('focused') == 'false' for row in windows)


def prior_install(hap, target):
    folder = PRIOR / 'native-tablet'
    report = phone.read(folder / 'report.json')
    closed = phone.read(PRIOR / 'device-tablet/closed.json')
    assert closed['closed'] and report['hap_sha256'] == phone.digest(hap)
    assert report['source_unchanged'] and report['tests_unchanged'] and report['target'] == target
    assert report['bundle'] == phone.BUNDLE and report['verdict'] == 'error'
    assert len(report['actions']) == 1 and report['actions'][0]['label'] == 'button-+ 新建笔记'
    click = phone.read(folder / report['actions'][0]['command_log'])
    assert click['argv'][1:3] == ['-t',target] and click['returncode'] == 0 and click['stdout'].strip() == 'No Error'
    install = phone.read(folder / 'command-004.json')
    assert install['argv'][1:4] == ['-t',target,'install'] and Path(install['argv'][4]).resolve() == hap.resolve()
    assert install['returncode'] == 0 and 'success' in install['stdout'].lower()
    click_at_ms = int(datetime.fromisoformat(click['started_at']).timestamp()*1000)
    return report['installed_metadata'], click_at_ms


def checked_placeholder(db, click_at_ms):
    if db['folders'] or db['note_tags'] or db['deleted_items'] or len(db['notes']) > 1:
        raise ValueError('Only an empty sandbox or the sole draft from the prior test may be resumed')
    if not db['notes']:
        return None
    row = db['notes'][0]
    if (row.get('title') != '无标题' or row.get('body') != '' or row.get('parent_id') != ''
            or row.get('deleted_time') != 0 or not row.get('id')
            or abs(row.get('created_time', 0) - click_at_ms) > 15000
            or not row['created_time'] <= row.get('updated_time', 0) <= click_at_ms + 15000):
        raise ValueError('Stored note did not match the prior empty draft and its creation receipt')
    return row['id']

def run(role):
    if role != 'tablet':
        raise ValueError('Resume applies only to the exact prior tablet attempt')
    source, hap, application = qualified_candidate()
    profile_name, port = startup.PROFILES[role]
    target = f'127.0.0.1:{port}'
    previous_package, click_time_ms = prior_install(hap, target)
    verified_draft_state = phone.read(SNAPSHOT)
    expected_draft_id = checked_placeholder(verified_draft_state, click_time_ms)
    if not expected_draft_id:
        raise ValueError('The acknowledged prior draft no longer has a validated database receipt')
    driver = phone.load_driver()
    driver.TARGET = target
    frozen = driver.frozen_test_hashes

    def hashes():
        result = frozen()
        for path in (Path(__file__), HERE / 'owned_device.py', PHONE / 'candidate-build.json', PHONE / 'candidate-plan.json',
                     PRIOR / 'native-tablet/report.json', PRIOR / 'native-tablet/command-025.json', SNAPSHOT):
            result[path.relative_to(ROOT).as_posix()] = phone.digest(path)
        return result

    driver.frozen_test_hashes = hashes

    class CandidateRunner(driver.HarmonyRunner):
        def command(self, *args):
            if args and args[0] == 'uninstall':
                raise ValueError('Unmounting or resetting existing apps is outside this test')
            return super().command(*args)

        def setup(self):
            self.result['device_scope'] = {role: 'pending'}
            api = self.command('shell', 'param', 'get', 'const.ohos.apiversion').strip()
            actual = self.command('shell', 'param', 'get', 'const.product.devicetype').strip()
            if (api, actual) != ('21', role):
                raise ValueError('Connected guest does not match the reviewed device')
            names = phone.bundle_list(self.command('shell', 'bm', 'dump', '-a'))
            if phone.BUNDLE not in names:
                raise ValueError('Previously installed isolated package not observed')
            metadata = self.command('shell', 'bm', 'dump', '-n', phone.BUNDLE)
            packet = json.loads(metadata[metadata.index('{'):metadata.rindex('}')+1])
            if packet.get('name', packet.get('bundleName')) != phone.BUNDLE:
                raise ValueError('Installed test package identity was not verified')
            for key in ('name','uid','installTime','updateTime','versionCode','appIdentifier'):
                if key not in previous_package or packet.get(key) != previous_package[key]:
                    raise ValueError('Package identity no longer matches the prior installation receipt')
            self.result.update(api_version=api, device_scope={role: 'actual-native-API21'},
                               installed_metadata=packet, hap_metadata=driver.hap_metadata(self.hap),
                               actual_device_type=actual, continued_existing_isolated_install=True,
                               installed_byte_hash={'status':'unverified','reason':'Device package bytes were not read'})
            self.start()
            initial = self.database('resume-verify-existing-test-draft')
            if initial != verified_draft_state:
                raise ValueError('Tablet database changed since the read-only draft verification')
            self.owned_draft = expected_draft_id
            self.result['resume_draft_id'] = self.owned_draft
            self.persist()

        def button(self, text):
            if (text == '+ 新建笔记' and self.task == driver.TASK_IDS[0]
                    and getattr(self, 'owned_draft', None)):
                # Continue the prior acknowledged creation through the same body of create().
                self.owned_draft = None
                return self.tap('resume-first-test-draft', {'type':'Text','text':'无标题'})
            return super().button(text)

        def task_create(self):
            result = super().task_create()
            if self.result.get('resume_draft_id') and self.ids.get('A') != self.result['resume_draft_id']:
                raise ValueError('Saved A identity did not match the verified draft')
            return result

        def capture(self, label):
            deadline = time.monotonic() + 6
            while True:
                observed = super().capture(label)
                path = self.output / observed['evidence']
                raw = json.loads(path.with_name('native.json').read_text(encoding='utf-8-sig'))
                if not status_bars_only(raw) or time.monotonic() >= deadline:
                    scoped = scoped_observation(raw, observed)
                    write_json(path, scoped)
                    return scoped
                # A router transition can briefly return only the system status/navigation bars.
                time.sleep(0.25)

    with device_lease(), single_device(role, HERE / f'device-{role}', inventory_parser=phone.bundle_list,
                                       application=application) as device:
        if (device['target'], device['profile'], device['reused']) != (target, profile_name, False):
            raise ValueError('Device process was not launched by this run')
        result = CandidateRunner(source, hap, HERE / f'native-{role}', target, True).run()
    counts = Counter(c['status'] for c in result['checks'])
    print(json.dumps({'role': role, 'verdict': result['verdict'], 'counts': counts,
                      'actions': len(result['actions'])}, ensure_ascii=False), flush=True)
    return result['verdict'] == 'passed'


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in CONFIG_SHA256:
        raise SystemExit('Select tablet or 2in1')
    raise SystemExit(0 if run(sys.argv[1]) else 1)
