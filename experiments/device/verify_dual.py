"""Build the two actual model repairs and validate them in separate HarmonyOS guests."""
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

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
INTEGRATION=HERE.with_name('deepseek-n07-integration-20261207')
sys.path.insert(0,str(INTEGRATION))
from verify_integration import APP_SCOPE, CASE, CONTROLLER, PAGE, SEARCH_CASE, prepare_with_read_retry
from verify_integration import comparison_inputs, phone
from rehearse import IGNORED_SOURCE_NAMES, SOURCE_FILE, PortalRelayModel, apply_patchset, copy_source
from rehearse import inspect_project, read, read_hap, select_hap, sha, tree_hashes, write_json
from send_budget_control import authorized_inputs, validate_candidate
from haprepair.portal_device import device_lease
import private_phone

BUNDLE='cn.lancenas.joplinhap.haptest20261207dualmodel'
SOURCE=Path.home()/'HapTestDeepSeekDual20261207'
ROLES=('tablet','2in1','phone')


def verified_proposal():
    plan,handoff,_,source=authorized_inputs()
    _,_,prior,report=comparison_inputs()
    assert report['source']==str(source) and prior['hapSHA256']==report['hap_sha256']
    outcome=read(INTEGRATION/'outcome.json')
    assert outcome['status']=='validated-proposal' and outcome['requestAttempts']==1 and outcome['automaticRetries']==0
    assert outcome['finishReason']=='stop' and outcome['maxOutputTokens']==plan['maxOutputTokens']==2048
    raw=read(INTEGRATION/'run-01/response.json')
    assert raw['choices'][0]['finish_reason']=='stop' and raw['usage']==outcome['usage']
    saved=read(INTEGRATION/'validated-model-proposal.json')
    assert saved['origin']=='deepseek-relay-native-N07'
    independently=validate_candidate(PortalRelayModel(),raw,handoff,source)
    assert all(independently[k]==saved[k] for k in ('files','diff','edits','replacement_match_policy'))
    assert len(saved['files'])==1 and saved['files'][0]['path']==PAGE
    assert tree_hashes(source,IGNORED_SOURCE_NAMES)==report['source_hashes']
    return source,report,saved


def build():
    source,report,proposal=verified_proposal()
    copy_source(source,SOURCE)
    assert tree_hashes(SOURCE,IGNORED_SOURCE_NAMES)==report['source_hashes']
    apply_patchset(SOURCE,proposal)
    manifest=SOURCE/APP_SCOPE
    original=manifest.read_bytes()
    old=report['bundle'].encode()
    assert original.count(old)==1
    manifest.write_bytes(original.replace(old,BUNDLE.encode()))
    expected=report['source_hashes'] | {PAGE:proposal['files'][0]['after_sha256'],APP_SCOPE:sha(manifest)}
    assert tree_hashes(SOURCE,IGNORED_SOURCE_NAMES)==expected
    assert sha(SOURCE/SOURCE_FILE)==report['source_hashes'][SOURCE_FILE]
    reference=read(INTEGRATION/'build.json')
    assert {k for k in expected if expected[k]!=reference['sourceHashes'][k]}=={APP_SCOPE,PAGE}
    assert expected[PAGE]!=reference['sourceHashes'][PAGE]
    toolchain=read(ROOT/'out/harmony-app-qualification-20261018/toolchain.json')
    with (HERE/'build.log').open('xb') as log:
        result=subprocess.run(toolchain['command'],cwd=SOURCE,env=dict(os.environ,**toolchain['session_environment']),
                              stdout=log,stderr=subprocess.STDOUT,timeout=240)
    assert result.returncode==0 and b'BUILD SUCCESSFUL' in (HERE/'build.log').read_bytes()
    assert tree_hashes(SOURCE,IGNORED_SOURCE_NAMES)==expected
    app=inspect_project(SOURCE)
    hap=select_hap(SOURCE,app)
    compiled=read_hap(hap)
    assert compiled['bundle']==app['bundle']==BUNDLE and set(ROLES)<=set(compiled['deviceTypes'])
    (HERE/'model-n07.diff').write_text(proposal['diff'],encoding='utf-8')
    origins={SEARCH_CASE:'DeepSeek N04 actual proposal',CASE:'DeepSeek N07 actual proposal'}
    write_json(HERE/'build.json',dict(source=str(SOURCE),sourceHashes=expected,hap=str(hap),hapSHA256=sha(hap),
        application=app,compiled=compiled,patchOrigins=origins,
        n07ProposalSHA256=sha(INTEGRATION/'validated-model-proposal.json'),
        n04HAPSHA256=report['hap_sha256'],buildLogSHA256=sha(HERE/'build.log')))
    print('Built the package from both actual model responses.',flush=True)


def native(role):
    assert role in ROLES
    _,prior,proposal=verified_proposal()
    build=read(HERE/'build.json')
    hap=Path(build['hap'])
    assert Path(build['source'])==SOURCE and sha(hap)==build['hapSHA256']
    assert tree_hashes(SOURCE,IGNORED_SOURCE_NAMES)==build['sourceHashes']
    assert build['sourceHashes'][PAGE]==proposal['files'][0]['after_sha256']
    assert build['n07ProposalSHA256']==sha(INTEGRATION/'validated-model-proposal.json')
    output=HERE/f'native-{role}'
    device=HERE/f'device-{role}'
    assert not output.exists() and not device.exists()
    if shutil.disk_usage(HERE).free<12*1024**3:
        raise ValueError('Insufficient host disk space for this guest')
    spec=importlib.util.spec_from_file_location('dual_model_window_scope',CONTROLLER/'verify_candidate.py')
    window=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(window)
    profile,port=window.startup.PROFILES[role]
    target=f'127.0.0.1:{port}'
    driver=phone.load_driver()
    phone.BUNDLE=driver.BUNDLE=BUNDLE
    driver.TARGET=target
    driver.DATABASE_DIR='/data/app/el2/100/database/'+BUNDLE+'/entry/rdb'
    frozen=driver.frozen_test_hashes

    def hashes():
        base=frozen()
        assert all(prior['test_hashes'][name]==value for name,value in base.items())
        files=(Path(__file__),HERE/'build.json',Path(window.__file__),CONTROLLER/'owned_device.py',
               INTEGRATION/'validated-model-proposal.json',INTEGRATION/'verify_integration.py')
        return base|{p.relative_to(ROOT).as_posix():sha(p) for p in files}

    driver.frozen_test_hashes=hashes

    class DualRunner(driver.HarmonyRunner):
        def command(self,*args):
            if args[0]=='uninstall' or (args[0]=='install' and args!=('install',str(hap))):
                raise ValueError('Only the fresh dual-model package may be installed')
            return super().command(*args)

        def setup(self):
            api=self.command('shell','param','get','const.ohos.apiversion').strip()
            kind=self.command('shell','param','get','const.product.devicetype').strip()
            if (api,kind)!=('21',role):
                raise ValueError('Connected emulator does not match the expected device role')
            names=phone.bundle_list(self.command('shell','bm','dump','-a'))
            if BUNDLE in names:
                raise ValueError('The declared fresh namespace already exists')
            marker=self.command('install',str(hap))
            if not re.search(r'(?i)install.*success|success.*install',marker):
                raise ValueError('Candidate installation did not receive a positive response')
            raw=self.command('shell','bm','dump','-n',BUNDLE)
            info=json.loads(raw[raw.index('{'):raw.rindex('}')+1])
            assert info['name']==BUNDLE
            self.result.update(api_version=api,device_scope={role:'actual-native-API21'},
                hap_metadata=driver.hap_metadata(hap),installed_metadata=info,
                installed_byte_hash={'status':'unverified','reason':'Protected HAP bytes not read'})
            self.start()
            self.persist()

        def capture(self,label):
            deadline=time.monotonic()+6
            while True:
                observed=super().capture(label)
                path=self.output/observed['evidence']
                raw=read(path.with_name('native.json'))
                if not window.status_bars_only(raw) or time.monotonic()>=deadline:
                    scoped=window.scoped_observation(raw,observed)
                    write_json(path,scoped)
                    return scoped
                time.sleep(0.25)

    if role=='phone':
        def read_retry(folder,application):
            original=phone_prepare
            callback=lambda _role,_target,out,app: original(out,app)
            prepare_with_read_retry(callback,role,target,folder,application)

        controller=private_phone
        phone_prepare=controller.prepare_screen
    else:
        controller=sys.modules[window.single_device.__module__]
        original=controller.prepare_screen

        def read_retry(name,endpoint,folder,application):
            prepare_with_read_retry(original,name,endpoint,folder,application)

    with patch.object(controller,'prepare_screen',read_retry),device_lease(), \
            controller.single_device(role,device,inventory_parser=phone.bundle_list,
                                     application=build['application']) as owned:
        assert (owned['profile'],owned['target'],owned['reused'])==(profile,target,False)
        report=DualRunner(SOURCE,hap,output,target,True).run()
    assert read(device/'closed.json')['closed']
    checks={row['id']:row for row in report['checks']}
    assert len(checks)==8
    record=dict(role=role,profile=profile,closed=True,status=report['verdict'],hapSHA256=sha(hap),
        reportSHA256=sha(output/'report.json'),patchOrigins=build['patchOrigins'],
        cases={case:row['status'] for case,row in checks.items()},actions=len(report['actions']),
        databases=len(report['databases']),screenshots=len(report['screenshots']),
        searchSeconds=checks[SEARCH_CASE].get('bounded_final_observed_seconds_after_back'),
        trashParent=checks[CASE].get('observed_parent'))
    write_json(HERE/f'verification-{role}.json',record)
    print(json.dumps(record,ensure_ascii=False),flush=True)
    return report['verdict']=='passed'


if __name__=='__main__':
    if sys.argv[1:]==['--build']:
        build()
    elif len(sys.argv)==3 and sys.argv[1]=='--native' and sys.argv[2] in ROLES:
        raise SystemExit(0 if native(sys.argv[2]) else 1)
    else:
        raise SystemExit('Use --build or --native {tablet,2in1,phone}')
