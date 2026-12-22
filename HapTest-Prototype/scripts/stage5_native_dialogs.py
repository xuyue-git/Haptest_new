"""Native confirmation controls for the fixed research wrappers."""
from pathlib import Path
import json
import re
import tempfile
import time

from haprepair.devices import import_android,native_action,run_command,select_node
from haprepair.evidence import import_haptest,write_json

ROOT=Path(__file__).resolve().parents[1]
MESSAGE='Delete this expense?'


def confirmation_action(evidence: dict, platform: str, accept: bool) -> list[str]:
    if platform not in ('android','harmony') or type(accept) is not bool:
        raise ValueError('Explicit platform and boolean confirmation choice required')
    if platform=='android':
        select_node(evidence,{'resource_id':'android:id/message','text':MESSAGE})
        selector={'resource_id':'android:id/button1' if accept else 'android:id/button2',
                  'type':'android.widget.Button','text':'OK' if accept else 'CANCEL'}
    else:
        dialog=select_node(evidence,{'type':'AlertDialog','text':MESSAGE})
        evidence=dict(evidence,nodes=[n for n in evidence['nodes'] if n['path'].startswith(dialog['path']+'/')])
        selector={'type':'Text','text':'确定' if accept else '取消'}
    return native_action(platform,{'action':'tap','selector':selector},evidence)


def native_expense_controls(page, platform: str, target: str, output: Path) -> bool:
    """Same healthy contract, with observed native Cancel/OK and unchanged app bytes."""
    from stage4_business import add_expense,expense_state
    output.mkdir(parents=True,exist_ok=False)
    tool=(Path.home()/'HapTestAndroidSdk/platform-tools/adb.exe').as_posix() if platform=='android' else 'C:/Program Files/Huawei/DevEco Studio/sdk/default/openharmony/toolchains/hdc.exe'
    base=[tool,'-s' if platform=='android' else '-t',target]
    def command(args,folder,name):
        return run_command(base+args,ROOT,folder/(name+'.json'),timeout=20).decode('utf-8','replace')
    def snapshot(folder):
        folder.mkdir(parents=True)
        if platform=='android':
            command(['shell','uiautomator','dump','/sdcard/stage5-confirm.xml'],folder,'dump')
            xml=command(['shell','cat','/sdcard/stage5-confirm.xml'],folder,'read')
            (folder/'native.xml').write_text(xml,encoding='utf-8')
            sizes=re.findall(r'(\d+)x(\d+)',command(['shell','wm','size'],folder,'display'))
            if not sizes:raise ValueError('Actual Android display size unavailable')
            width,height=map(int,sizes[-1]);ev=import_android(xml,'native-delete-confirm',width,height)
        else:
            raw=command(['shell','uitest','dumpLayout','-p','/data/local/tmp/stage5-confirm.json'],folder,'dump')
            if 'DumpLayout saved' not in raw:raise ValueError('Native layout unavailable')
            raw=command(['shell','cat','/data/local/tmp/stage5-confirm.json'],folder,'read')
            (folder/'native.json').write_text(raw,encoding='utf-8');ev=import_haptest(json.loads(raw),'native-delete-confirm')
        write_json(folder/'evidence.json',ev);return ev
    def choose(accept):
        label='accept' if accept else 'cancel';folder=output/label;folder.mkdir()
        hold=lambda dialog:None
        page.on('dialog',hold)
        try:
            # ponytail: schedule existing DOM handler; only the native button supplies its result.
            with page.expect_event('dialog',timeout=5000) as opened:
                page.evaluate('() => {setTimeout(()=>document.querySelector(".btn-delete").click(),0);return true;}')
            if opened.value.type!='confirm' or opened.value.message!=MESSAGE:
                raise ValueError('Unexpected research dialog')
            deadline=time.monotonic()+8;poll=0
            while True:
                ev=snapshot(folder/f'before-{poll:02}')
                try:args=confirmation_action(ev,platform,accept);break
                except ValueError:
                    if time.monotonic()>=deadline:raise
                poll+=1
            with tempfile.TemporaryDirectory(prefix='HapTestStage5-') as temporary:
                local=Path(temporary)/'native.png'
                remote='/sdcard/stage5-confirm.png' if platform=='android' else '/data/local/tmp/stage5-confirm.png'
                command(['shell','screencap','-p',remote] if platform=='android' else ['shell','uitest','screenCap','-p',remote],folder,'screen')
                command(['pull',remote,str(local)] if platform=='android' else ['file','recv',remote,str(local)],folder,'transfer')
                png=local.read_bytes()
                if not png.startswith(b'\x89PNG\r\n\x1a\n'):raise ValueError('Native screenshot not PNG')
                (folder/'native.png').write_bytes(png)
            command(args,folder,'single-native-choice')
            page.wait_for_function('() => true',timeout=5000)
            deadline=time.monotonic()+8;poll=0
            while True:
                ev=snapshot(folder/f'after-{poll:02}')
                if not any(n.get('text')==MESSAGE for n in ev['nodes']):break
                if time.monotonic()>=deadline:raise ValueError('Native confirmation did not close')
                poll+=1
            write_json(folder/'choice.json',{'accepted':accept,'native_command':args,'choice_actions':1,
                'message':MESSAGE,'closed':True,'delete_trigger':'Scheduled original DOM click; no overridden confirm result',
                'capture_scope':'Native hierarchy and raw system PNG captured sequentially; raster rotation not normalized.'})
        finally:page.remove_listener('dialog',hold)
    original=expense_state(page);headers=page.locator('thead th').all_text_contents()
    page.reload();reloaded=expense_state(page)
    page.locator('#filter-category').select_option('Bills');filtered=expense_state(page)
    page.locator('#filter-category').select_option('All')
    choose(False);canceled=expense_state(page)
    choose(True)
    page.wait_for_function("JSON.parse(localStorage.getItem('expense-tracker-data')||'[]').length===0",timeout=5000)
    deleted=expense_state(page)
    add_expense(page,text='Negative control',amount='-1');negative=expense_state(page)
    proof={'headers':headers,'original':original,'reloaded':reloaded,'filtered':filtered,
           'canceled':canceled,'deleted':deleted,'negative':negative}
    passed=(headers==['Description','Category','Date','Amount (₹)','Action'] and
        reloaded['stored']==original['stored'] and reloaded['rows']==original['rows'] and reloaded['chart'] and
        filtered['total']=='0.00' and len(filtered['stored'])==len(original['stored']) and
        canceled['stored']==original['stored'] and not deleted['stored'] and not negative['stored'] and deleted['total']=='0.00')
    write_json(output/'business-proof.json',dict(proof,passed=passed));return passed
