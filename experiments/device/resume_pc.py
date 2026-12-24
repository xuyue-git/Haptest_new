"""Resume PC after an exact installed test bundle was blocked by the guest lock screen."""
import re
import shutil
import time
from pathlib import Path
from unittest.mock import patch

import verify_dual as dual
from haprepair.devices import native_action
from scripts.consistency_dynamic import NativeApp

HERE = dual.HERE
ROLE = '2in1'
TARGET = '127.0.0.1:15555'
PC_LOCK = 'ScreenLock-SCBScreenLock_Screen_lock_home'
LOCKS = (PC_LOCK, 'ScreenLockRootComponent')
ATTEMPT = HERE.with_name(HERE.name + '-pc-desktop-ready')


def locked_window(raw, evidence):
    focused = [(i, child.get('attributes', {})) for i, child in enumerate(raw['children'])
               if child.get('attributes', {}).get('focused') == 'true']
    if len(focused) != 1 or focused[0][1].get('bundleName') != 'com.ohos.sceneboard':
        return dict(evidence, nodes=[])
    prefix = f'root/{focused[0][0]}/'
    return dict(evidence, nodes=[node for node in evidence['nodes'] if node.get('path', '').startswith(prefix)])


def desktop_ready(raw, evidence):
    focused = [window for window in raw['children']
               if window.get('attributes', {}).get('focused') == 'true']
    scene_windows = [f'root/{i}/' for i, window in enumerate(raw['children'])
                     if window.get('attributes', {}).get('bundleName') == 'com.ohos.sceneboard']
    keys = {node.get('key') for node in evidence['nodes']
            if any(node.get('path', '').startswith(prefix) for prefix in scene_windows)}
    desktop_and_dock = {'SCBDesktop_EffectComponent','h1_launcher_feature_toggleHome_showDesktop'}
    return len(focused) <= 1 and desktop_and_dock <= keys and not keys.intersection(LOCKS)


def unlock_pc(app):
    deadline = time.monotonic() + 50
    observe_only_until = time.monotonic() + 18
    receipt = {'gesture': None, 'unlocked': False}
    for trial in range(1, 30):
        folder = app.folder / f'{trial:02}-read'
        try:
            evidence = app.snapshot(folder)
        except (ValueError, RuntimeError) as error:
            if (str(error) != 'No fresh Harmony native hierarchy' and 'dumpLayout' not in str(error)):
                raise
        else:
            raw = dual.json.loads((folder / 'native.json').read_text(encoding='utf-8-sig'))
            scoped = locked_window(raw, evidence)
            all_nodes = scoped['nodes']
            lock_keys = [node['key'] for node in all_nodes if node.get('key') in LOCKS]
            if desktop_ready(raw, evidence):
                receipt.update(unlocked=True, desktop=folder.relative_to(app.output).as_posix())
                dual.write_json(app.output / 'unlock.json', receipt)
                return
            if any(re.search(r'password|passcode|pin(input|entry)|密码', node.get('key', ''), re.I)
                   or 'password' in node.get('type', '').lower() for node in all_nodes):
                break
            if len(lock_keys) == 1 and receipt['gesture'] is None and time.monotonic() >= observe_only_until:
                args = native_action('harmony', {'action':'swipe_up','selector':{'key':lock_keys[0]}}, scoped)
                receipt['gesture'] = {'args':args,'observedLock':lock_keys[0],
                                      'evidence':folder.relative_to(app.output).as_posix(),'acknowledged':False}
                dual.write_json(app.output / 'unlock.json', receipt)
                app.command(*args)
                receipt['gesture']['acknowledged'] = True
                dual.write_json(app.output / 'unlock.json', receipt)
        if time.monotonic() >= deadline:
            break
        time.sleep(1)
    dual.write_json(app.output / 'unlock.json', receipt)
    raise RuntimeError('PC never reached the verified desktop; stop before application launch')


def main():
    first = HERE / 'native-2in1'
    first_record = dual.read(HERE / 'verification-2in1.json')
    prior = dual.read(first / 'report.json')
    build = dual.read(HERE / 'build.json')
    assert first_record['reportSHA256'] == dual.sha(first / 'report.json')
    assert prior['target'] == TARGET and prior['bundle'] == dual.BUNDLE
    assert first_record['status'] == prior['verdict'] == 'error'
    assert prior['actions'] == prior['databases'] == [] and prior['observations'] == []
    assert str(prior.get('harness_error','')).endswith('command-006.json')
    assert '10106102' in dual.read(first / 'command-006.json')['stdout']
    assert dual.read(HERE / 'device-2in1' / 'closed.json')['closed']
    install = dual.read(first / 'command-004.json')
    assert install['returncode'] == 0 and install['argv'][1:5] == ['-t',TARGET,'install',build['hap']]
    assert 'install bundle successfully' in install['stdout']
    assert prior['hap_sha256'] == build['hapSHA256'] == dual.sha(Path(build['hap']))
    expected = prior['installed_metadata']
    assert expected['installTime'] > 0 and expected['installTime'] == expected['updateTime']
    original = dual.phone.load_driver

    def load_driver():
        driver = original()
        initialize = driver.HarmonyRunner.__init__

        def attach(runner, *args):
            frozen = driver.frozen_test_hashes
            adapter = Path(__file__).relative_to(dual.ROOT).as_posix()
            driver.frozen_test_hashes = lambda: frozen() | {adapter:dual.sha(Path(__file__))}
            initialize(runner, *args)

            def setup():
                if runner.command('shell','param','get','const.ohos.apiversion').strip() != '21':
                    raise ValueError('Unexpected API')
                if runner.command('shell','param','get','const.product.devicetype').strip() != ROLE:
                    raise ValueError('Unexpected device role')
                raw = runner.command('shell','bm','dump','-n',dual.BUNDLE)
                info = dual.json.loads(raw[raw.index('{'):raw.rindex('}')+1])
                keys = ('name','installTime','updateTime','versionCode','appId','uid')
                assert all(key in info and info[key] == expected[key] for key in keys)
                start = dual.read(ATTEMPT / 'device-2in1' / 'startup.json')
                prior_start = dual.read(HERE / 'device-2in1' / 'startup.json')
                assert start['target'] == prior_start['target'] == runner.result['target']
                assert start['configSHA256'] == prior_start['configSHA256']
                folder = ATTEMPT / 'pc-unlock'
                folder.mkdir()
                unlock_pc(NativeApp(ROLE, TARGET, build['application'], folder))
                runner.result.update(api_version='21', device_scope={ROLE:'actual-native-API21'},
                    hap_metadata=driver.hap_metadata(runner.hap),installed_metadata=info,
                    installed_byte_hash={'status':'unverified','reason':'Protected HAP bytes not read'},
                    resumed_before_actions={'originalReportSHA256':first_record['reportSHA256'],
                        'originalInstallReceiptSHA256':dual.sha(first / 'command-004.json'),
                        'unlockSHA256':dual.sha(folder / 'unlock.json')})
                runner.start()
                runner.persist()

            runner.setup = setup

        driver.HarmonyRunner.__init__ = attach
        return driver

    ATTEMPT.mkdir(exist_ok=False)
    shutil.copyfile(HERE / 'build.json', ATTEMPT / 'build.json')
    assert dual.sha(HERE/'build.json') == dual.sha(ATTEMPT/'build.json')
    with patch.object(dual,'HERE',ATTEMPT), patch.object(dual.phone,'load_driver',load_driver):
        return dual.native(ROLE)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)

