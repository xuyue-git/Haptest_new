"""Build and test an isolated combination of the verified N04 patch and an N07 proposal."""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = HERE.with_name('deepseek-n04-tablet-control-20261206')
CONTROLLER = HERE.with_name('candidate-tablet-verified-20261202')
sys.path[:0] = [str(BASE),str(CONTROLLER)]
from run_control import MODEL, ROLE, comparison_inputs, phone
from prepare_n07 import CASE, PAGE, REFERENCE, fake_response, validate_candidate
from rehearse import CASE as SEARCH_CASE
from rehearse import IGNORED_SOURCE_NAMES, PortalRelayModel, SOURCE_FILE, apply_patchset, copy_source
from rehearse import inspect_project, read, read_hap, select_hap, sha, tree_hashes, write_json
from haprepair.portal_device import device_lease
from scripts.consistency_harmony_joplin import read_database

BUNDLE = 'cn.lancenas.joplinhap.haptest20261207n07reference'
SOURCE = Path.home()/'HapTestN07IntegrationReference20261207'
APP_SCOPE = 'AppScope/app.json5'
NATIVE = HERE/'native-tablet'
DEVICE = HERE/'device-tablet'


def validated_reference():
    _,_,receipt,report = comparison_inputs()
    request=read(BASE/'next-n07-plan.json')
    source=Path(request['source'])
    assert report['source']==str(source) and receipt['hapSHA256']==request['measuredHAPSHA256']
    assert tree_hashes(source,IGNORED_SOURCE_NAMES)==request['sourceHashes']==report['source_hashes']
    edits=[e for e in read(REFERENCE)['edits'] if e['path']==PAGE]
    proposal=validate_candidate(PortalRelayModel(),fake_response(edits),
                                read(BASE/'next-n07-handoff-local.json'),source)
    assert len(proposal['files'])==1 and proposal['files'][0]['path']==PAGE
    return source,report,proposal


def build():
    source,report,proposal=validated_reference()
    copy_source(source,SOURCE)
    assert tree_hashes(SOURCE,IGNORED_SOURCE_NAMES)==report['source_hashes']
    apply_patchset(SOURCE,proposal)
    manifest=SOURCE/APP_SCOPE
    data=manifest.read_bytes()
    measured_bundle=report['bundle'].encode()
    assert data.count(measured_bundle)==1
    manifest.write_bytes(data.replace(measured_bundle,BUNDLE.encode()))
    expected=dict(report['source_hashes'],**{PAGE:proposal['files'][0]['after_sha256'],APP_SCOPE:sha(manifest)})
    assert tree_hashes(SOURCE,IGNORED_SOURCE_NAMES)==expected
    assert expected[SOURCE_FILE]==report['source_hashes'][SOURCE_FILE]
    assert expected[PAGE]==read(ROOT/'out/mate70-native-20261202/candidate-plan.json')['candidateHashes'][PAGE]
    toolchain=read(ROOT/'out/harmony-app-qualification-20261018/toolchain.json')
    log=HERE/'build.log'
    with log.open('xb') as output:
        result=subprocess.run(toolchain['command'],cwd=SOURCE,env=dict(os.environ,**toolchain['session_environment']),
                              stdout=output,stderr=subprocess.STDOUT,timeout=240)
    assert result.returncode==0 and b'BUILD SUCCESSFUL' in log.read_bytes()
    assert tree_hashes(SOURCE,IGNORED_SOURCE_NAMES)==expected
    app=inspect_project(SOURCE)
    hap=select_hap(SOURCE,app)
    assert read_hap(hap)['bundle']==BUNDLE and 'tablet' in read_hap(hap)['deviceTypes']
    (HERE/'reference-n07.diff').write_text(proposal['diff'],encoding='utf-8')
    write_json(HERE/'build.json',dict(source=str(SOURCE),sourceHashes=expected,hap=str(hap),hapSHA256=sha(hap),
        application=app,patchOrigins={SEARCH_CASE:'accepted DeepSeek proposal',CASE:'human reference'},
        buildLogSHA256=sha(log),measuredN04HAPSHA256=report['hap_sha256'],newModelCalls=0))
    print('The integrated reference HAP built successfully.',flush=True)


def prepare_with_read_retry(prepare,role,target,folder,application):
    try:
        prepare(role,target,folder,application)
    except subprocess.TimeoutExpired as error:
        if not isinstance(error.cmd,list) or error.cmd[1:7]!=['-t',target,'shell','uitest','dumpLayout','-p']:
            raise
        resumed=folder/'readiness-retry'
        resumed.mkdir()
        write_json(resumed/'reason.json',dict(operation='read native hierarchy',timeoutSeconds=error.timeout))
        prepare(role,target,resumed,application)


def native(folder):
    build=read(HERE/'build.json')
    _,_,prior_verdict,prior= comparison_inputs()
    hap=Path(build['hap'])
    assert Path(build['source'])==SOURCE and sha(hap)==build['hapSHA256']
    assert tree_hashes(SOURCE,IGNORED_SOURCE_NAMES)==build['sourceHashes']
    assert not NATIVE.exists() and not folder.exists()
    if shutil.disk_usage(HERE).free<12*1024**3:
        raise ValueError('Insufficient host disk space for this emulator run')
    spec=importlib.util.spec_from_file_location('n07_integration_window_scope',CONTROLLER/'verify_candidate.py')
    window=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(window)
    profile,port=window.startup.PROFILES[ROLE]
    target=f'127.0.0.1:{port}'
    assert target==prior['target'] and profile==prior_verdict['profile']
    driver=phone.load_driver()
    phone.BUNDLE=driver.BUNDLE=BUNDLE
    driver.TARGET=target
    driver.DATABASE_DIR='/data/app/el2/100/database/'+BUNDLE+'/entry/rdb'
    frozen=driver.frozen_test_hashes

    def hashes():
        base=frozen()
        assert all(prior['test_hashes'][name]==value for name,value in base.items())
        files=(Path(__file__),HERE/'build.json',Path(window.__file__),CONTROLLER/'owned_device.py')
        return {**base,**{p.relative_to(ROOT).as_posix():sha(p) for p in files}}

    driver.frozen_test_hashes=hashes

    class IntegrationRunner(driver.HarmonyRunner):
        def command(self,*args):
            if args[0]=='uninstall' or (args[0]=='install' and args!=('install',str(hap))):
                raise ValueError('Only this fresh integration package may be installed')
            return super().command(*args)

        def setup(self):
            api=self.command('shell','param','get','const.ohos.apiversion').strip()
            kind=self.command('shell','param','get','const.product.devicetype').strip()
            assert (api,kind)==('21',ROLE)
            bundles=phone.bundle_list(self.command('shell','bm','dump','-a'))
            assert BUNDLE not in bundles and prior['bundle'] in bundles
            marker=self.command('install',str(hap))
            assert re.search(r'(?i)install.*success|success.*install',marker)
            listing=self.command('shell','bm','dump','-n',BUNDLE)
            info=json.loads(listing[listing.index('{'):listing.rindex('}')+1])
            assert info['name']==BUNDLE
            self.result.update(api_version=api,device_scope={ROLE:'actual-native-API21'},
                hap_metadata=driver.hap_metadata(hap),installed_metadata=info,
                installed_byte_hash={'status':'unverified','reason':'Protected HAP bytes not read'})
            self.start()
            self.persist()

        def capture(self,label):
            deadline=time.monotonic()+6
            while True:
                observed=super().capture(label)
                file=self.output/observed['evidence']
                raw=read(file.with_name('native.json'))
                if not window.status_bars_only(raw) or time.monotonic()>=deadline:
                    scoped=window.scoped_observation(raw,observed)
                    write_json(file,scoped)
                    return scoped
                time.sleep(0.25)

    owner_module=sys.modules[window.single_device.__module__]
    prepare=owner_module.prepare_screen
    def prepare_once(role,target,output,application):
        prepare_with_read_retry(prepare,role,target,output,application)

    with patch.object(owner_module,'prepare_screen',prepare_once),device_lease(), \
            window.single_device(ROLE,folder,inventory_parser=phone.bundle_list,
                                 application=build['application']) as owned:
        assert (owned['profile'],owned['target'],owned['reused'])==(profile,target,False)
        result=IntegrationRunner(SOURCE,hap,NATIVE,target,True).run()
    close=read(folder/'closed.json')
    assert close['closed'] and close['pid']==owned['pid']
    checks={c['id']:c for c in result['checks']}
    assert len(checks)==8
    record=dict(status=result['verdict'],profile=profile,deviceReceipt=folder.name,closed=True,
        checks={name:check['status'] for name,check in checks.items()},hapSHA256=sha(hap),
        reportSHA256=sha(NATIVE/'report.json'),patchOrigins=build['patchOrigins'],newModelCalls=0,
        searchObservedSeconds=checks[SEARCH_CASE].get('bounded_final_observed_seconds_after_back'),
        trashParent=checks[CASE].get('observed_parent'),actions=len(result['actions']),
        screenshots=len(result['screenshots']),databases=len(result['databases']))
    write_json(HERE/'native-verification.json',record)
    print(json.dumps(record,ensure_ascii=False),flush=True)
    return result['verdict']=='passed'


if __name__=='__main__':
    if sys.argv[1:]==['--build']:
        build()
    elif sys.argv[1:]==['--native']:
        raise SystemExit(0 if native(DEVICE) else 1)
    elif sys.argv[1:]==['--native-after-admission']:
        if not (DEVICE/'inventory-before.json').is_file() or (DEVICE/'startup.json').exists():
            raise SystemExit('A recorded refusal before launch is required')
        raise SystemExit(0 if native(DEVICE.with_name('device-tablet-after-admission')) else 1)
    elif sys.argv[1:]==['--native-after-screen-timeout']:
        prior=read(DEVICE/'startup.json')
        closed=read(DEVICE/'closed.json')
        assert not prior['ready'] and 'dumpLayout' in prior['error'] and 'timed out' in prior['error']
        assert closed['closed'] and closed['pid']==prior['pid'] and not NATIVE.exists()
        raise SystemExit(0 if native(DEVICE.with_name('device-tablet-after-screen-timeout')) else 1)
    else:
        raise SystemExit('Use --build, --native or a declared pre-install recovery option')
