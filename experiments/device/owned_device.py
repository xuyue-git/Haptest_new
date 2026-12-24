"""One bounded launch of the existing tablet or PC profile; normal close only."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from haprepair import portal_device as private
from haprepair.portal_sequential import close_owned
from haprepair import portal_three_start as startup
from haprepair.evidence import timestamp,write_json
from haprepair.emulator_diagnostics import KernelPanicWatch

def check_kernel(watch,output,record):
    event=watch.check()
    if event is not None:
        record['kernelPanic']=event
        write_json(output/'kernel-panic.json',event)
        raise RuntimeError('Fresh IO-APIC timer kernel panic; no application work or automatic restart')

def wait_for_inventory(command,parser,*,timeout=120,pause=time.sleep,clock=time.monotonic):
    deadline=clock()+timeout
    while True:
        result=command()
        if result.get('returncode')==0:
            try:return parser(result.get('stdout',''))
            except ValueError:pass
        if clock()>=deadline:
            raise TimeoutError('Actual bundle service never returned a valid inventory; no install/reset allowed')
        pause(1)

CONFIG_SHA256 = {
    'tablet': '50f1a9e3afbc22d3a44a2038eab3c73f83424825f00e3be563fad546f8557651',
    '2in1': '0243988e8d4615b195745f3e36215d2ec6df99bd131dfbe23aacb86ff9f4f094',
}


def initial_admission(inventory):
    if inventory['processes'] or inventory['ports']:
        raise ValueError('A scoped emulator process or port already exists')
    if inventory['freePhysicalMiB'] < 2200:
        raise ValueError('Available physical memory is below 2200 MiB')
    return startup.memory_admission(inventory, {'guest': {'reused': False, 'ramMiB': 4096}})


def prepare_screen(role, target, output, application):
    # Reuse the existing bounded, exact-window preparation; never enter credentials.
    from scripts.consistency_dynamic import NativeApp
    preparation=output/'screen-preparation';preparation.mkdir()
    app=NativeApp(role,target,application,preparation)
    app.prepare_screen()
    write_json(preparation/'result.json',app.result)


@contextmanager
def single_device(role,output,*,inventory_parser,application):
    expected_config = CONFIG_SHA256[role]
    profile, port = startup.PROFILES[role]
    target = f'127.0.0.1:{port}'
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    deployed = startup.DEPLOYED
    config_path = deployed / profile / 'config.ini'
    original_config = config_path.read_bytes()
    if hashlib.sha256(original_config).hexdigest() != expected_config:
        raise ValueError('The reviewed emulator configuration changed')
    inventory = startup._inventory()
    write_json(output / 'inventory-before.json', inventory)
    settings = startup.plan_startups(inventory, roles=(role,))[role]
    if settings['profile'] != profile or settings['target'] != target or settings['ramMiB'] != 4096:
        raise ValueError('Unexpected emulator configuration or port')
    admission = initial_admission(inventory)
    record = dict(ready=False, profile=profile, target=target,
                  startedAt=timestamp(), memoryAdmission=admission, configSHA256=expected_config)
    write_json(output / 'startup.json', record)
    child=None
    try:
        panic_watch=KernelPanicWatch(deployed/profile/'kernel.log')
        argv=[str(private.EMULATOR),'-hvd',profile,'-path',str(deployed),
            '-imageRoot',str(startup.IMAGES),'-hdcport',str(port)]
        with (output/'launcher.stdout.log').open('xb') as stdout,(output/'launcher.stderr.log').open('xb') as stderr:
            child=subprocess.Popen(argv,cwd=private.EMULATOR.parent,stdout=stdout,stderr=stderr)
        record.update(pid=child.pid,argv=argv);write_json(output/'startup.json',record)
        deadline=time.monotonic()+150;attempt=0
        while time.monotonic()<deadline:
            check_kernel(panic_watch,output,record)
            attempt+=1
            private._command([str(private.HDC),'tconn',target],output,f'{attempt:03}-connect',timeout=6)
            shell=private._command([str(private.HDC),'-t',target,'shell','echo','HAPTEST_HARMONY_READY'],output,f'{attempt:03}-shell',timeout=6)
            if shell.get('returncode')==0 and shell.get('stdout','').strip()=='HAPTEST_HARMONY_READY':break
            if child.poll() is not None:raise RuntimeError('Private emulator exited before readiness')
            time.sleep(2)
        else:raise RuntimeError('Emulator did not become ready in 150 seconds; no repeated launch')
        check_kernel(panic_watch,output,record)
        current = startup._inventory()
        write_json(output / 'inventory-after.json', current)
        observed = startup.plan_startups(current, roles=(role,))[role]
        owners = {int(row['OwningProcess']) for row in current['ports'] if int(row['LocalPort']) == port}
        if observed['pid'] != child.pid or observed['target'] != target or owners != {child.pid}:
            raise ValueError('Ready HDC target is not the owned emulator process')
        for key,parameter,expected in [('api','const.ohos.apiversion','21'),('type','const.product.devicetype',role)]:
            result=private._command([str(private.HDC),'-t',target,'shell','param','get',parameter],output,key)
            if result.get('returncode')!=0 or result.get('stdout','').strip()!=expected:
                raise ValueError('Actual private API/device type mismatch')
        record['shellVerifiedAt']=timestamp();write_json(output/'startup.json',record)
        service_attempt=0
        def inventory_query():
            nonlocal service_attempt
            check_kernel(panic_watch,output,record)
            service_attempt+=1
            return private._command([str(private.HDC),'-t',target,'shell','bm','dump','-a'],output,
                f'bundle-ready-{service_attempt:03}',timeout=6)
        bundles=wait_for_inventory(inventory_query,inventory_parser)
        record['bundleServiceReady']=True;record['observedBundleCount']=len(bundles)
        write_json(output/'startup.json',record)
        prepare_screen(role, target, output, application)
        record['screenReady']=True
        record.update(ready=True,verifiedAt=timestamp());write_json(output/'startup.json',record)
        yield dict(target=target,profile=profile,reused=False,pid=child.pid)
    except Exception as error:
        record['error']=str(error);raise
    finally:
        record['finishedAt']=timestamp();write_json(output/'startup.json',record)
        if child is not None:close_owned(role,child,output)
        if config_path.read_bytes()!=original_config:raise ValueError('Private profile config changed; do not continue')
