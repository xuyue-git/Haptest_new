"""Reuse the verified research WebView; identify current device/socket and loaded bytes."""
import argparse
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from haprepair.cdp import connect_cdp,forwarded_endpoint,select_socket,probe_native_input
from haprepair.devices import run_command,import_android,select_node,capture_haptest
from haprepair.evidence import write_json,timestamp
from haprepair.repair import digest
from stage4_business import todo_state,expense_state
from stage4_protocol import SPECS,FILES,case_passed


def candidate_check(page,case):
    """Same business contract on the attached engine; CDP keys are not IME acceptance."""
    if case.startswith('todo-'):
        def create(text):
            page.locator('.new-todo').fill(text);page.locator('.new-todo').press('Enter')
        if case=='todo-bulk-keyboard':
            for text in ('Keyboard task one','Keyboard task two'):create(text)
            page.keyboard.press('Tab');focused=page.evaluate("document.activeElement.matches('.toggle-all')")
            page.keyboard.press('Space');first=todo_state(page)
            page.keyboard.press('Space');second=todo_state(page)
            page.locator('.toggle-all-label').click();pointer=todo_state(page)
            page.locator('.todo-list .toggle').first.click();individual=todo_state(page)
            page.locator('a[href="#/completed"]').click();page.locator('a[href="#/completed"].selected').wait_for()
            completed=page.locator('.todo-list li').count()
            page.locator('a[href="#/active"]').click();page.locator('a[href="#/active"].selected').wait_for()
            active=page.locator('.todo-list li').count()
            data={'keyboard_completed':focused and first['master'] and len(first['tasks'])==2 and all(t['completed'] for t in first['tasks']),
                'keyboard_reverted':not second['master'] and len(second['tasks'])==2 and not any(t['completed'] for t in second['tasks']),
                'pointer_control':pointer['master'] and len(pointer['tasks'])==2 and all(t['completed'] for t in pointer['tasks']),
                'individual_control':len(individual['tasks'])==2 and not individual['tasks'][0]['completed'] and individual['tasks'][1]['completed'] and completed==active==1}
        else:
            create('Task one');page.locator('.toggle-all-label').click();complete=todo_state(page)
            page.locator('.clear-completed').click();empty=todo_state(page)
            for text in ('Keep active','Clear completed'):create(text)
            page.locator('.todo-list .toggle').last.click();page.locator('.clear-completed').click();mixed=todo_state(page)
            data={'empty':not empty['tasks'],'master_unchecked':not empty['master'],'main_hidden':empty['mainHidden'] and empty['footerHidden'],
                'controls_ok':complete['master'] and complete['tasks'][0]['completed'] and mixed['tasks']==[{'text':'Keep active','completed':False}]}
        return {'actual':data,'passed':case_passed(case,data),'input_scope':'CDP keyboard/pointer delivery in real WebView; no native IME/hardware-key acceptance'}
    from stage4_business import add_expense,expense_controls
    empty_width=expense_state(page)['outerWidth'];add_expense(page,text='Literal <b>expense</b>');normal=expense_state(page)
    controls=expense_controls(page) and normal['rows'][0][0]=='Literal <b>expense</b>' and normal['total']=='12.34' and normal['chart']
    if case=='expense-date':
        add_expense(page,date='2024-02-29');leap=expense_state(page)
        data={'selected_date':'2026-01-15','stored_date':normal['stored'][0]['date'],'expected_date':'15 Jan 2026',
            'displayed_date':normal['rows'][0][2],'leap_date_correct':leap['rows'][0][2]=='29 Feb 2024' and leap['stored'][0]['date']=='2024-02-29','controls_ok':controls}
    else:
        bounds=page.evaluate('''() => ({documentUnclipped:![document.body,document.documentElement].some(n=>['hidden','clip'].includes(getComputedStyle(n).overflowX)),
            cardsFit:Array.from(document.querySelectorAll('.grid>.card')).every(n=>{const r=n.getBoundingClientRect();return r.left>=0 && r.right<=innerWidth+0.5;})})''')
        data={'outer_width':max(empty_width,normal['outerWidth']),'viewport_width':normal['width'],'controls_ok':controls,**bounds}
    return {'actual':data,'passed':case_passed(case,data),'input_scope':'Real WebView DOM UI controls, native dialogs; current native width only'}


def main(output,source,platform='android',case=None):
    from playwright.sync_api import sync_playwright
    if output.exists():raise ValueError('Fresh output required')
    output.mkdir(parents=True)
    adb=(Path.home()/'HapTestAndroidSdk/platform-tools/adb.exe').as_posix() if platform=='android' else 'C:/Program Files/Huawei/DevEco Studio/sdk/default/openharmony/toolchains/hdc.exe'
    target='emulator-5556' if platform=='android' else '127.0.0.1:5555'
    bundle='com.caloriebuddies.androidresearch' if platform=='android' else 'com.caloriebuddies.harmony'
    index=0
    def command(*args):
        nonlocal index
        index+=1
        return run_command([adb,'-s' if platform=='android' else '-t',target,*args],ROOT,output/f'command-{index:02}.json',timeout=40).decode('utf-8','replace')
    state={'started_at':timestamp(),'platform':platform,'target':target,'bundle':bundle,'generation_requests':0,
        'scope':'Research wrapper asset delivery and native pointer delivery. DOM value/change setup; no IME or native keyboard acceptance.',
        'apps':[]}
    try:
        if platform=='android':
            state['focus']=next(line for line in command('shell','dumpsys','window').splitlines() if 'mCurrentFocus' in line)
            if bundle not in state['focus']:raise ValueError('Research package not foreground')
        socket=select_socket(command('shell','cat','/proc/net/unix'),command('shell','pidof',bundle))
        state['socket']=socket
        with forwarded_endpoint(platform,adb,target,socket,output/'forward') as endpoint,sync_playwright() as p:
            browser=connect_cdp(p.chromium,endpoint,preserve_browser_defaults=True)
            try:
                pages=[page for context in browser.contexts for page in context.pages]
                if len(pages)!=1:raise ValueError('Expected one attached research WebView')
                page=pages[0];page.set_default_timeout(5000)
                page.route('**/*google-analytics*',lambda route:route.abort())
                page.route('https://cdn.jsdelivr.net/npm/chart.js',lambda route:route.fulfill(path=str(ROOT/'out/stage4-vendor-20261008/chart.js'),content_type='application/javascript'))
                apps=[next(spec['app'] for spec in SPECS if spec['id']==case)] if case else ['todomvc-es5','expense-tracker']
                for app in apps:
                    folder=output/app;folder.mkdir()
                    errors=[];received={}
                    def collect(request):
                        from urllib.parse import urlsplit
                        name=urlsplit(request.url).path.removeprefix('/'+app+'/')
                        local=source/app/name
                        if urlsplit(request.url).path.startswith('/'+app+'/') and local.is_file():
                            response=request.response();received[name]=digest(response.body())
                    page.on('requestfinished',collect)
                    error_handler=lambda error:errors.append(str(error))
                    page.on('pageerror',error_handler)
                    page.goto('http://127.0.0.1:8080/'+app+'/index.html')
                    page.evaluate('localStorage.removeItem("expense-tracker-data")');page.reload()
                    if case:
                        timezone=None
                        if case=='expense-date':
                            timezone=page.context.new_cdp_session(page);timezone.send('Emulation.setTimezoneOverride',{'timezoneId':'Pacific/Honolulu'})
                        try:business=candidate_check(page,case)
                        finally:
                            if timezone:
                                timezone.send('Emulation.setTimezoneOverride',{'timezoneId':''});timezone.detach()
                        checks={'candidate_business':business['passed']}
                    elif app=='todomvc-es5':
                        page.locator('.new-todo').evaluate("el=>{el.value='Native qualification';el.dispatchEvent(new Event('change',{bubbles:true}));}")
                        before=todo_state(page)
                        page.locator('.todo-list .toggle').evaluate('el=>el.click()')
                        complete=todo_state(page)
                        checks={'task_created':len(before['tasks'])==1,'individual_completed':len(complete['tasks'])==1 and complete['tasks'][0]['completed'],
                            'known_master_sync_defect':not complete['master']}
                    else:
                        for name,value in (('description','Native qualification'),('amount','12.34'),('date','2026-01-15'),('category','Food')):
                            page.locator('#'+name).evaluate('(el,v)=>{el.value=v;el.dispatchEvent(new Event("input",{bubbles:true}));}',value)
                        page.locator('button[type=submit]').evaluate('el=>el.click()')
                        after=expense_state(page)
                        checks={'row_created':len(after['stored'])==1,'total_correct':after['total']=='12.34','genuine_chart':after['chart']}
                    if platform=='android':
                        command('shell','uiautomator','dump','/sdcard/haptest-stage4-frame.xml')
                        xml=command('shell','cat','/sdcard/haptest-stage4-frame.xml')
                        (folder/'native.xml').write_text(xml,encoding='utf-8')
                        native_ev=import_android(xml,app,752,1632);web_type='android.webkit.WebView'
                    else:
                        native_ev=capture_haptest('http://127.0.0.1:7793',folder/'native',app,bundle,target);web_type='Web'
                    frame=select_node(native_ev,{'type':web_type,'scope':'outermost'})['rect']
                    ev=page.evaluate((ROOT/'haprepair/probe.js').read_text(encoding='utf-8'),{'sourceDocument':'index.html'})
                    native=probe_native_input(page,ev,lambda x,y:command('shell',*(('input','tap') if platform=='android' else ('uitest','uiInput','click')),str(x),str(y)),frame)
                    page.screenshot(path=str(folder/'webview.png'))
                    loaded=set(FILES[app]).issubset(received) and all(value==digest((source/app/name).read_bytes()) for name,value in received.items())
                    record={'app':app,'checks':checks,'page_errors':[str(e) for e in errors],
                        'viewport':ev['viewport'],'native_frame':frame,'loaded_hashes':received,'loaded_source_matches':loaded,
                        'native_pointer':native,'browser_version':browser.version}
                    if case:record.update(case=case,candidate_business=business)
                    record['passed']=all(value for key,value in checks.items() if not key.startswith('known_')) and loaded and not errors and native['status']=='passed'
                    state['apps'].append(record);write_json(folder/'qualification.json',record)
                    page.remove_listener('requestfinished',collect);page.remove_listener('pageerror',error_handler)
                    write_json(output/'qualification.json',state)
            finally:browser.close()
        state['status']='qualified' if all(app['passed'] for app in state['apps']) else 'failed-preserved'
    except Exception as error:
        state.update(status='failed-preserved',error=repr(error));raise
    finally:
        state['completed_at']=timestamp();write_json(output/'qualification.json',state)
    print(json.dumps({'status':state['status'],'apps':[(app['app'],app['passed']) for app in state['apps']]}))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,required=True);parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--platform',choices=['android','harmony'],default='android')
    parser.add_argument('--case',choices=[spec['id'] for spec in SPECS])
    args=parser.parse_args();main(args.out.resolve(),args.source.resolve(),args.platform,args.case)
