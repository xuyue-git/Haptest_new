"""One bounded launch of the existing Mate 70 Pro profile; normal close only."""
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

PROFILE, PORT = startup.PROFILES['phone']
TARGET = f'127.0.0.1:{PORT}'
CONFIG_SHA256 = '070e2ed02da3bb39eb21e5d366606cefc298a38821bb30be614dee2834a32744'


def initial_admission(inventory):
    if inventory['processes'] or inventory['ports']:
        raise ValueError('A scoped emulator process or port already exists')
    if inventory['freePhysicalMiB'] < 2200:
        raise ValueError('Available physical memory is below 2200 MiB')
    return startup.memory_admission(inventory, {'phone': {'reused': False, 'ramMiB': 4096}})


def prepare_screen(output, application):
    # Reuse the existing bounded, exact-window preparation; never enter credentials.
    from scripts.consistency_dynamic import NativeApp
    preparation=output/'screen-preparation';preparation.mkdir()
    app=NativeApp('phone',TARGET,application,preparation)
    app.prepare_screen()
    write_json(preparation/'result.json',app.result)


@contextmanager
def single_device(role,output,*,inventory_parser,application):
    if role!='phone':raise ValueError('Only the declared private phone is allowed')
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    deployed = startup.DEPLOYED
    config_path = deployed / PROFILE / 'config.ini'
    original_config = config_path.read_bytes()
    if hashlib.sha256(original_config).hexdigest() != CONFIG_SHA256:
        raise ValueError('The reviewed Mate 70 Pro configuration changed')
    inventory = startup._inventory()
    write_json(output / 'inventory-before.json', inventory)
    settings = startup.plan_startups(inventory, roles=('phone',))['phone']
    if settings['profile'] != PROFILE or settings['target'] != TARGET or settings['ramMiB'] != 4096:
        raise ValueError('Unexpected Mate 70 Pro configuration or port')
    admission = initial_admission(inventory)
    record = dict(ready=False, profile=PROFILE, target=TARGET,
                  startedAt=timestamp(), memoryAdmission=admission, configSHA256=CONFIG_SHA256)
    write_json(output / 'startup.json', record)
    child=None
    try:
        panic_watch=KernelPanicWatch(deployed/PROFILE/'kernel.log')
        argv=[str(private.EMULATOR),'-hvd',PROFILE,'-path',str(deployed),
            '-imageRoot',str(startup.IMAGES),'-hdcport',str(PORT)]
        with (output/'launcher.stdout.log').open('xb') as stdout,(output/'launcher.stderr.log').open('xb') as stderr:
            child=subprocess.Popen(argv,cwd=private.EMULATOR.parent,stdout=stdout,stderr=stderr)
        record.update(pid=child.pid,argv=argv);write_json(output/'startup.json',record)
        deadline=time.monotonic()+150;attempt=0
        while time.monotonic()<deadline:
            check_kernel(panic_watch,output,record)
            attempt+=1
            private._command([str(private.HDC),'tconn',TARGET],output,f'{attempt:03}-connect',timeout=6)
            shell=private._command([str(private.HDC),'-t',TARGET,'shell','echo','HAPTEST_HARMONY_READY'],output,f'{attempt:03}-shell',timeout=6)
            if shell.get('returncode')==0 and shell.get('stdout','').strip()=='HAPTEST_HARMONY_READY':break
            if child.poll() is not None:raise RuntimeError('Private emulator exited before readiness')
            time.sleep(2)
        else:raise RuntimeError('Private phone did not become ready in 150 seconds; no repeated launch')
        check_kernel(panic_watch,output,record)
        current = startup._inventory()
        write_json(output / 'inventory-after.json', current)
        observed = startup.plan_startups(current, roles=('phone',))['phone']
        owners = {int(row['OwningProcess']) for row in current['ports'] if int(row['LocalPort']) == PORT}
        if observed['pid'] != child.pid or observed['target'] != TARGET or owners != {child.pid}:
            raise ValueError('Ready HDC target is not the owned Mate 70 Pro process')
        for key,parameter,expected in [('api','const.ohos.apiversion','21'),('type','const.product.devicetype','phone')]:
            result=private._command([str(private.HDC),'-t',TARGET,'shell','param','get',parameter],output,key)
            if result.get('returncode')!=0 or result.get('stdout','').strip()!=expected:
                raise ValueError('Actual private API/device type mismatch')
        record['shellVerifiedAt']=timestamp();write_json(output/'startup.json',record)
        service_attempt=0
        def inventory_query():
            nonlocal service_attempt
            check_kernel(panic_watch,output,record)
            service_attempt+=1
            return private._command([str(private.HDC),'-t',TARGET,'shell','bm','dump','-a'],output,
                f'bundle-ready-{service_attempt:03}',timeout=6)
        bundles=wait_for_inventory(inventory_query,inventory_parser)
        record['bundleServiceReady']=True;record['observedBundleCount']=len(bundles)
        write_json(output/'startup.json',record)
        prepare_screen(output, application)
        record['screenReady']=True
        record.update(ready=True,verifiedAt=timestamp());write_json(output/'startup.json',record)
        yield dict(target=TARGET,profile=PROFILE,reused=False,pid=child.pid)
    except Exception as error:
        record['error']=str(error);raise
    finally:
        record['finishedAt']=timestamp();write_json(output/'startup.json',record)
        if child is not None:close_owned('phone',child,output)
        if config_path.read_bytes()!=original_config:raise ValueError('Private profile config changed; do not continue')
