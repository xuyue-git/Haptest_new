"""Compose existing device/CDP helpers for the disposable stage-two account.

Values are entered without keyboard focus; real UI handlers perform login.
This intentionally does not claim native keyboard coverage.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from haprepair.cdp import connect_cdp, forwarded_endpoint, select_page, select_socket
from haprepair.evidence import timestamp, write_json
from haprepair.pipeline import collect
from haprepair.analysis import analyze
from haprepair.devices import import_android, select_node
from playwright.sync_api import sync_playwright


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--account', type=Path, help='Optional disposable account; login through UI')
    parser.add_argument('--register', action='store_true', help='Create the supplied new disposable account first')
    parser.add_argument('--food', type=Path, help='Add the supplied unique food through the UI and verify server acknowledgement')
    parser.add_argument('--expected-intake', type=int)
    parser.add_argument('--capture', action='store_true', help='Collect configured native and WebView assertions after the flow')
    parser.add_argument('--scroll-dashboard', action='store_true', help='Use ordinary dashboard scrolling before the declared capture state')
    parser.add_argument('--food-regression', action='store_true', help='Android native update/delete and rejected real UI add; keep durable base intake')
    parser.add_argument('--logout', action='store_true', help='Click real profile logout and assert server session is unauthorized')
    args = parser.parse_args()
    if args.register and not args.account:
        parser.error('--register requires --account')
    config = json.loads(args.manifest.read_text(encoding='utf-8'))
    target = config['targets'][0]
    if args.out.exists():
        raise ValueError('Choose a fresh output directory to preserve failures')
    args.out.mkdir(parents=True)
    proof = {'started_at': timestamp(), 'platform': target['platform'],
             'target': target['target'], 'page_errors': [], 'console_errors': [],
             'failed_requests': [], 'input_scope': 'DOM values/events without focus; real UI login handler; native keyboard not covered'}
    base = [target['tool'], '-s' if target['platform'] == 'android' else '-t', target['target']]

    def shell(*values: str) -> str:
        return subprocess.check_output(base + ['shell', *values], timeout=15,
                                       text=True, encoding='utf-8', errors='replace')

    try:
        if target['platform'] == 'android':
            remote_xml='/sdcard/haptest-stage2-preflight-'+uuid.uuid4().hex+'.xml'
            dump_result=shell('uiautomator','dump',remote_xml)
            (args.out/'native-preflight-command.txt').write_text(dump_result,encoding='utf-8')
            if 'dumped to: '+remote_xml not in dump_result:
                raise AssertionError('Fresh native hierarchy dump was not confirmed; no cached XML or business actions allowed')
            native_xml=shell('cat',remote_xml)
            (args.out/'native-preflight.xml').write_text(native_xml,encoding='utf-8')
            native_views=[node for node in ET.fromstring(native_xml).iter('node')
                          if node.get('class')=='android.webkit.WebView' and node.get('package')==target['bundle']]
            if not native_views:
                raise AssertionError('Require a foreground native research WebView before any business action; system dialogs must be resolved first')
            host=select_node(import_android(native_xml,'preflight',1,1),{'type':'android.webkit.WebView','scope':'outermost'})
            proof['native_preflight']={'accessibility_webview_nodes':len(native_views),'unique_outermost_host':host['rect']}
        socket = select_socket(shell('cat', '/proc/net/unix'), shell('pidof', target['bundle']))
        proof['socket'] = socket
        with forwarded_endpoint(target['platform'], target['tool'], target['target'], socket,
                                args.out / 'forward') as endpoint:
            with sync_playwright() as playwright:
                browser = connect_cdp(playwright.chromium, endpoint,
                                      preserve_browser_defaults=target['webview'].get('preserve_browser_defaults',False))
                try:
                    page = select_page([p for c in browser.contexts for p in c.pages], target['webview']['page_url'])
                    page.set_default_timeout(30000)
                    page.on('pageerror', lambda error: proof['page_errors'].append(str(error)))
                    page.on('console', lambda message: proof['console_errors'].append(message.text[:500]) if message.type == 'error' else None)
                    page.on('requestfailed', lambda request: proof['failed_requests'].append({'url': request.url, 'error': request.failure}))
                    proof['before'] = snapshot(page)
                    if args.account:
                        account = json.loads(args.account.read_text(encoding='utf-8'))
                        if args.register:
                            page.locator('#screen-landing .btn-outline').click()
                            page.locator('#screen-signup.active').wait_for(state='visible')
                            for field,value in [('Full Name',account.get('full_name','HapTest Android Stage2')),
                                                ('Email',account['email']),('Password',account['password']),
                                                ('Confirm Password',account['password'])]:
                                enter(page, '#screen-signup input[placeholder="'+field+'"]', value)
                            page.locator('#screen-signup .btn-outline').click()
                            page.locator('#screen-login-input.active').wait_for(state='visible')
                            page.locator('#__cb_modal_mask__.show #__cb_m_ok__').wait_for(state='visible')
                            proof['registration_modal'] = page.locator('#__cb_m_body__').inner_text()
                            page.locator('#__cb_m_ok__').click()
                            page.locator('#__cb_modal_mask__.show').wait_for(state='hidden')
                        if page.locator('#screen-landing.active').is_visible():
                            page.locator('#screen-landing .btn-primary').click()
                        page.locator('#screen-login-input.active').wait_for(state='visible')
                        for field in ('email', 'password'):
                            selector = '#screen-login-input input[placeholder="' + field.title() + '"]'
                            enter(page, selector, account[field])
                        page.locator('#screen-login-input .btn-primary').click()
                        page.locator('#screen-dashboard.active').wait_for(state='visible')
                        page.wait_for_timeout(1500)
                        proof['login'] = snapshot(page)
                        if proof['login']['session_status'] != 200 or proof['login']['session'].get('userId') != proof['login']['uid']:
                            raise AssertionError('Real UI login must establish the matching authenticated native/WebView session')
                    if args.food:
                        food=json.loads(args.food.read_text(encoding='utf-8'))
                        proof['food_modal']=add_food_ui(page,food)
                        page.wait_for_function('''async name => {
                          const response=await fetch('/api/food/listByDate',{method:'POST',credentials:'same-origin',
                            headers:{'Content-Type':'application/json'},body:JSON.stringify({userId:window.__cb_dbUserId,date:new Date().toLocaleDateString('en-CA')})});
                          if(!response.ok)return false;
                          const data=await response.json();return data.ok && data.items.some(item=>item.foodName===name);
                        }''',arg=food['name'],polling=500,timeout=30000)
                        proof['food']=food
                        page.locator('#master-nav button[onclick*="screen-dashboard"]').click()
                    if args.food_regression:
                        if target['platform'] != 'android':
                            raise ValueError('Native food regression is explicitly Android-only')
                        base_intake=snapshot(page)['intake']
                        extra={'name':'Android CRUD '+uuid.uuid4().hex[:8],'calories':100}
                        proof['regression']={'scope':'Real UI adds; actual native bridge update/delete methods, not their detail UI buttons','base_intake':base_intake}
                        proof['regression']['add_modal']=add_food_ui(page,extra)
                        wait_server_food(page,extra['name'],100)
                        extra_state=snapshot(page)
                        item=next(i for i in extra_state['/food/listByDate']['body']['items'] if i['foodName']==extra['name'])
                        edited=extra['name']+' edited'
                        page.evaluate('p=>Android.foodUpdate(p.clientId,p.date,String(p.ts),p.name,"125","")',{'clientId':item['clientId'],'date':item['date'],'ts':item['ts'],'name':edited})
                        wait_server_food(page,edited,125)
                        proof['regression']['after_native_update']=snapshot(page)
                        page.evaluate('id=>Android.foodDelete(id)',item['clientId'])
                        page.wait_for_function('''async id=>{const r=await fetch('/api/food/listByDate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({userId:window.__cb_dbUserId,date:new Date().toLocaleDateString('en-CA')})});return r.ok && !(await r.json()).items.some(i=>i.clientId===id);}''',arg=item['clientId'],polling=500)
                        page.evaluate('()=>Android.requestFoodSync("30")')
                        page.wait_for_function('value=>CB.getIntake()===value',arg=base_intake)
                        proof['regression']['after_native_delete_and_sync']=snapshot(page)
                        invalid={'name':'Rejected calories '+uuid.uuid4().hex[:8],'calories':20001}
                        message=add_food_ui(page,invalid)
                        page.wait_for_function('value=>CB.getIntake()===value',arg=base_intake)
                        rejected=snapshot(page)
                        assert 'added' not in message.lower(), 'Invalid add reported success'
                        assert not any(i['foodName']==invalid['name'] for i in rejected['/food/listByDate']['body']['items']), 'Invalid food persisted'
                        assert rejected['/summary/get']['body']['intakeToday']==base_intake, 'Rejected add changed server intake'
                        proof['regression']['invalid_ui_add']={'food':invalid,'modal':message,'state':rejected}
                        page.locator('#master-nav button[onclick*="screen-dashboard"]').click()
                    if args.expected_intake is not None:
                        page.wait_for_function('value=>CB.getIntake()===value',arg=args.expected_intake,timeout=30000)
                    if args.scroll_dashboard:
                        proof['dashboard_scroll'] = page.locator('#screen-dashboard.active').evaluate('el=>{const before=el.scrollTop;el.scrollTop=el.scrollHeight;return {before,after:el.scrollTop,clientHeight:el.clientHeight,scrollHeight:el.scrollHeight};}')
                    proof['after'] = snapshot(page)
                    if args.expected_intake is not None:
                        actual=proof['after']
                        if actual['session_status'] != 200 or actual['/summary/get']['body']['intakeToday'] != args.expected_intake:
                            raise AssertionError('Expected authenticated durable server intake, not only local UI state')
                    page.screenshot(path=str(args.out / 'screenshot.png'))
                    if args.logout:
                        page.locator('#master-nav button[onclick*="screen-profile-display"]').click()
                        page.locator('#screen-profile-display.active .menu-item').filter(has_text='Log Out').click()
                        page.wait_for_function('()=>window.__cb_dbUserId===0')
                        proof['logout']=snapshot(page)
                        assert proof['logout']['session_status']==401, 'Logout retained authenticated server session'
                        page.screenshot(path=str(args.out/'logout.png'))
                finally:
                    browser.close()
        if args.capture:
            evidence=collect(target,Path(config['source']),args.out/'capture',config)
            analysis=analyze(evidence,Path(config['source']))
            write_json(args.out/'analysis.json',analysis)
            proof['capture']={'issues':len(analysis['issues']),'unknown':analysis['unsupported'],
                              'passed':sum(check['passed'] for check in evidence['checks']),
                              'total':len(evidence['checks'])}
        proof['completed_at'] = timestamp()
    except Exception as error:
        proof['error'] = repr(error)
        raise
    finally:
        write_json(args.out / 'proof.json', proof)
        print(json.dumps({key: value for key, value in proof.items() if key != 'socket'}, ensure_ascii=True))


def enter(page, selector: str, value: str) -> None:
    # ponytail: existing DOM events avoid the IME's first-run consent activity.
    page.locator(selector).evaluate('(el,value)=>{el.value=value;el.dispatchEvent(new Event("input",{bubbles:true}));el.dispatchEvent(new Event("change",{bubbles:true}));}',value)


def add_food_ui(page, food: dict) -> str:
    page.locator('#master-nav button[onclick*="screen-foodlog"]').click()
    page.locator('#screen-foodlog.active').wait_for(state='visible')
    enter(page,'#custom-food-name',food['name'])
    enter(page,'#custom-food-kcal',str(food['calories']))
    page.locator('#btn-custom-add').click()
    page.locator('#__cb_modal_mask__.show #__cb_m_ok__').wait_for(state='visible')
    message=page.locator('#__cb_m_body__').inner_text()
    page.locator('#__cb_m_ok__').click()
    page.locator('#__cb_modal_mask__.show').wait_for(state='hidden')
    return message


def wait_server_food(page, name: str, calories: int) -> None:
    page.wait_for_function('''async value=>{const r=await fetch('/api/food/listByDate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({userId:window.__cb_dbUserId,date:new Date().toLocaleDateString('en-CA')})});return r.ok && (await r.json()).items.some(i=>i.foodName===value.name && i.calories===value.calories);}''',arg={'name':name,'calories':calories},polling=500,timeout=30000)


def snapshot(page) -> dict:
    return page.evaluate('''async () => {
      const session = await fetch('/api/auth/session', {credentials:'same-origin'});
      const auth = await session.json();
      const uid = window.__cb_dbUserId || (window.CB?.getUser?.()?.dbUserId) || 0;
      const date = new Date().toLocaleDateString('en-CA');
      const result = {active:document.querySelector('.screen.active')?.id,
        viewport:{width:visualViewport.width,height:visualViewport.height},
        uid, intake:window.CB?.getIntake?.(), dashboard:document.querySelector('#screen-dashboard .cal-big')?.textContent,
        session_status:session.status, session:auth};
      const documentBytes=await (await fetch('/',{cache:'no-store',credentials:'same-origin'})).arrayBuffer();
      result.source_document_sha256=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',documentBytes)),v=>v.toString(16).padStart(2,'0')).join('');
      if (session.ok && uid > 0) for (const path of ['/food/listByDate','/summary/get']) {
        const response=await fetch('/api'+path,{method:'POST',credentials:'same-origin',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({userId:uid,date})});
        result[path]={status:response.status,body:await response.json()};
      }
      return result;
    }''')


if __name__ == '__main__':
    main()
