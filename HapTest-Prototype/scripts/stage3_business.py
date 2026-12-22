"""Fresh per-case accounts, real server state and unchanged/candidate static sources."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import secrets
import sys
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'scripts'))
from stage2_business import enter, add_food_ui, snapshot, wait_server_food
from haprepair.analysis import analyze
from haprepair.evidence import timestamp, write_json
from haprepair.functional import FunctionTrace
from haprepair.repair import digest

DOCUMENT = 'src/main/resources/static/index.html'
RESOURCES = {'/':DOCUMENT, '/index.html':DOCUMENT,
             '/js/platform.js':'src/main/resources/static/js/platform.js',
             '/css/harmony.css':'src/main/resources/static/css/harmony.css'}
REQUIREMENTS = {
    'invalid-food-queue':'Reject 20001 calories without persistent/local contamination; a subsequent valid 100-calorie food must persist, queue must drain, and both intakes must equal 100. A separate fresh account must accept and persist a valid 20000-calorie food with both intakes equal to 20000.',
    'food-upper-bound':'A valid 20000-calorie food must persist with an empty queue and local/server intakes equal to 20000.',
    'negative-goal':'Reject -2345 with the existing invalid-number error and preserve the prior server goal; a following valid 2200 goal must persist.',
    'profile-delayed-response':'When a genuine successful response is held for 2500ms, remain pending with submission disabled and no failure modal until delivery; eventually report and persist the supplied profile.',
    'calendar-calorie-collision':'Two adjacent days with server-accepted 20000-calorie foods must retain visible complete day-associated labels, no overlapping text rectangles, and at least 9px text at 241, 301 and 376px.'}


def evaluate_case(case, data):
    if case == 'invalid-food-queue':
        passed = (data['invalid_server_absent'] and data['valid_server_present'] and data['queue_empty']
                  and data['local_intake'] == data['server_intake'] == 100)
    elif case == 'food-upper-bound':
        passed = data['valid_server_present'] and data['queue_empty'] and data['local_intake'] == data['server_intake'] == 20000
    elif case == 'negative-goal':
        passed = (data['negative_rejected'] and data['after_negative'] == data['old_goal']
                  and data['after_positive'] == 2200)
    elif case == 'profile-delayed-response':
        before = data['before']
        passed = (before['waiting'] is True and before['save_disabled'] is True and not before.get('modal')
                  and data['server_saved'] and data['eventual_success'])
    elif case == 'calendar-calorie-collision':
        passed = (data['labels_present'] and data['overlaps'] == 0 and data['server_values_correct']
                  and data['min_font_size'] >= 9)
    else:
        raise ValueError('Unknown stage-three case')
    return [{'id':case, 'action':'assert_business', 'requirement':REQUIREMENTS[case],
             'expected':REQUIREMENTS[case], 'actual':data, 'passed':bool(passed),
             **({'diagnostic_kind':'text-overlap'} if case=='calendar-calorie-collision' else {})}]


def profile_feedback_succeeded(visible, message):
    return visible and ('saved' in message.lower() or '保存成功' in message or '已保存' in message)


def dismiss(page):
    messages=[]
    for _ in range(6):
        if not page.locator('#__cb_modal_mask__.show').is_visible():
            break
        messages.append(page.locator('#__cb_m_body__').inner_text())
        page.locator('#__cb_m_ok__').click()
        page.wait_for_timeout(100)
    return messages


def goal_feedback_rejected(messages):
    lowered=[message.strip().lower() for message in messages]
    return (any(message == 'please enter a valid number, e.g. 1800' for message in lowered)
            and not any(any(word in message for word in ('saved','success','已保存')) for message in lowered))


def register_login(page, output):
    account={'email':'stage3-eval-'+uuid.uuid4().hex[:12]+'@example.test',
             'password':secrets.token_urlsafe(18),'full_name':'Stage Three Evaluation'}
    private=(Path.home()/'HapTestStage3/20261003/private')
    private.mkdir(parents=True,exist_ok=True)
    write_json(private/(uuid.uuid4().hex+'-account.json'),account)
    page.locator('#screen-landing .btn-outline').click()
    for field,value in [('Full Name',account['full_name']),('Email',account['email']),
                        ('Password',account['password']),('Confirm Password',account['password'])]:
        enter(page,'#screen-signup input[placeholder="'+field+'"]',value)
    page.locator('#screen-signup .btn-outline').click()
    page.locator('#screen-login-input.active').wait_for(state='visible')
    page.locator('#__cb_modal_mask__.show').wait_for(state='visible'); dismiss(page)
    for field in ('email','password'):
        enter(page,'#screen-login-input input[placeholder="'+field.title()+'"]',account[field])
    page.locator('#screen-login-input .btn-primary').click()
    page.locator('#screen-dashboard.active').wait_for(state='visible')
    page.wait_for_timeout(800)
    state=snapshot(page)
    assert state['session_status']==200 and state['intake']==0
    write_json(output/'login.json',state)
    return state


def set_goal(page, value):
    page.locator('#master-nav button[onclick*="screen-goals"]').click()
    page.locator('#screen-goals .btn.btn-primary').click()
    page.locator('#__cb_goal_input').fill(str(value))
    page.locator('#__cb_goal_ok').click()
    page.wait_for_timeout(700)
    # A rejected input can leave its input dialog open; only cancel after measuring.
    messages=dismiss(page)
    if page.locator('#__cb_goal_cancel').is_visible():
        page.locator('#__cb_goal_cancel').click()
    return messages


def probe(page, source, output, case, width=None):
    if width is not None:
        page.set_viewport_size({'width':width,'height':743})
    page.evaluate('() => document.fonts.ready')
    page.wait_for_timeout(150)
    options={'sourceDocument':DOCUMENT, 'sourceStylesheets':{'/css/harmony.css':RESOURCES['/css/harmony.css']},
             'textGroups':{'calendar-calories':'#cbCalGrid .cb-day-kcal'} if case=='calendar-calorie-collision' else {}}
    evidence=page.evaluate((ROOT/'haprepair/probe.js').read_text(encoding='utf-8'),options)
    evidence.update(schema=1,scenario=case,producer='playwright-chromium',
                    capabilities=['geometry','text','text-metrics','hit-test','text-ranges'])
    raw_analysis=analyze(evidence,source)
    # The calendar intentionally covers detail controls. Declare foreground scope before trials.
    if case=='calendar-calorie-collision':
        foreground=page.evaluate('()=>Array.from(document.querySelectorAll("#cbCalModal,#cbCalModal *")).filter(e=>e.id).map(e=>e.id)')
        evidence['nodes']=[node for node in evidence['nodes'] if node['key'] in foreground
                           or any(a['selector']=='#cbCalModal' for a in node.get('ancestor_evidence',[]))]
    analysis=analyze(evidence,source)
    output.mkdir(parents=True,exist_ok=True)
    write_json(output/'evidence.json',evidence)
    write_json(output/'raw-analysis.json',raw_analysis)
    write_json(output/'analysis.json',analysis)
    page.screenshot(path=str(output/'screenshot.png'))
    return evidence,analysis


def run_case(page, case, source, output):
    output.mkdir(parents=True,exist_ok=False)
    proof={'case':case,'started_at':timestamp(),'source_hashes':{},'page_errors':[],
           'scope':'Real Chrome UI and authenticated server state; not native device acceptance'}
    def serve(route):
        name=RESOURCES.get(urlsplit(route.request.url).path)
        if name:
            path=source/name
            proof['source_hashes'][name]=digest(path.read_bytes())
            route.fulfill(path=str(path),content_type='text/html; charset=utf-8' if path.suffix=='.html' else
                          'text/javascript; charset=utf-8' if path.suffix=='.js' else 'text/css; charset=utf-8')
        else:
            route.continue_()
    page.route('http://127.0.0.1:8080/**',serve)
    page.on('pageerror',lambda error:proof['page_errors'].append(str(error)))
    try:
        page.goto('http://127.0.0.1:8080/',wait_until='load')
        login=register_login(page,output)
        proof['uid']=login['uid']
        trace=FunctionTrace(page)
        if case=='negative-goal':
            old=login['/summary/get']['body']['goalDaily']
            messages=set_goal(page,-2345)
            negative=snapshot(page)
            proof['negative_messages']=messages
            positive_messages=set_goal(page,2200)
            positive=snapshot(page)
            data={'old_goal':old,'after_negative':negative['/summary/get']['body']['goalDaily'],
                  'after_positive':positive['/summary/get']['body']['goalDaily'],
                  'negative_rejected':goal_feedback_rejected(messages)}
            proof.update(after_negative=negative,after_positive=positive,positive_messages=positive_messages)
        elif case=='food-upper-bound':
            valid={'name':'Stage3 valid upper boundary','calories':20000}
            proof['valid_message']=add_food_ui(page,valid);page.wait_for_timeout(1500);dismiss(page)
            state=snapshot(page)
            items=state['/food/listByDate']['body']['items']
            data={'valid_server_present':any(item['foodName']==valid['name'] and item['calories']==20000 for item in items),
                  'queue_empty':page.evaluate('()=>JSON.parse(localStorage.getItem("cb_pending_"+window.__cb_dbUserId)||"[]").length===0'),
                  'local_intake':state['intake'],'server_intake':state['/summary/get']['body']['intakeToday']}
            proof['after']=state
        elif case=='invalid-food-queue':
            invalid={'name':'Stage3 rejected','calories':20001}
            valid={'name':'Stage3 valid after rejection','calories':100}
            proof['invalid_message']=add_food_ui(page,invalid);page.wait_for_timeout(600);dismiss(page)
            proof['valid_message']=add_food_ui(page,valid);page.wait_for_timeout(1500);dismiss(page)
            state=snapshot(page)
            items=state['/food/listByDate']['body']['items']
            data={'invalid_server_absent':not any(item['foodName']==invalid['name'] for item in items),
                  'valid_server_present':any(item['foodName']==valid['name'] and item['calories']==100 for item in items),
                  'queue_empty':page.evaluate('()=>JSON.parse(localStorage.getItem("cb_pending_"+window.__cb_dbUserId)||"[]").length===0'),
                  'local_intake':state['intake'],'server_intake':state['/summary/get']['body']['intakeToday']}
            proof['after']=state
        elif case=='profile-delayed-response':
            page.locator('#master-nav button[onclick*="screen-profile-display"]').click()
            dismiss(page)
            page.locator('#screen-profile-display .btn.btn-outline').filter(has_text='EDIT PROFILE').click()
            for index,value in enumerate(['170','65','21','Female']):
                page.locator('#screen-profile input').nth(index).evaluate('(el,v)=>{el.value=v;el.dispatchEvent(new Event("input",{bubbles:true}));}',value)
            page.locator('#screen-profile select').select_option(index=1)
            def delay(route):
                response=route.fetch()
                page.wait_for_timeout(2500)
                proof['before_delivery']=page.evaluate('''()=>({waiting:window.__cb_waiting_saveProfile,
                    save_disabled:document.querySelector('#screen-profile .btn.btn-primary').disabled,
                    modal:document.querySelector('#__cb_modal_mask__.show #__cb_m_body__')?.textContent})''')
                page.screenshot(path=str(output/'before-delivery.png'))
                proof['genuine_response']=response.json()
                route.fulfill(response=response)
            page.route('**/api/profile/save',delay)
            page.locator('#screen-profile .btn.btn-primary').click()
            page.wait_for_timeout(3500)
            modal=page.locator('#__cb_m_body__').inner_text()
            server=page.evaluate('''async()=>{const r=await fetch('/api/profile/get',{method:'POST',headers:{'Content-Type':'application/json'},
                body:JSON.stringify({userId:window.__cb_dbUserId})});return {status:r.status,body:await r.json()};}''')
            proof['server_profile']=server;proof['delivered_modal']=modal
            profile=server['body']
            data={'before':proof['before_delivery'],'server_saved':server['status']==200
                  and float(profile.get('height',0))==170 and float(profile.get('weight',0))==65
                  and int(profile.get('age',0))==21 and profile.get('sex')=='Female',
                  'eventual_success':profile_feedback_succeeded(page.locator('#__cb_modal_mask__.show').is_visible(),modal)}
            page.unroute('**/api/profile/save',delay);dismiss(page)
        elif case=='calendar-calorie-collision':
            first={'name':'Stage3 previous day','calories':20000}
            add_food_ui(page,first);wait_server_food(page,first['name'],20000);dismiss(page)
            page.locator('#master-nav button[onclick*="screen-dashboard"]').click()
            page.locator('.cb-kcal-pill').first.click();page.locator('#fd-date').click()
            yesterday=(date.fromisoformat(page.evaluate('()=>todayKey()'))-timedelta(days=1)).isoformat()
            page.locator('#cbCalGrid .cb-day[data-date="'+yesterday+'"]').click();page.locator('#cbCalOk').click()
            page.wait_for_function('()=>JSON.parse(localStorage.getItem("cb_pending_"+window.__cb_dbUserId)||"[]").length===0')
            page.locator('#fd-back').click()
            second={'name':'Stage3 today','calories':20000}
            add_food_ui(page,second);wait_server_food(page,second['name'],20000);dismiss(page)
            server_days=page.evaluate('''async days=>{const result={};for(const day of days){const r=await fetch('/api/food/listByDate',
                {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({userId:window.__cb_dbUserId,date:day})});
                result[day]={status:r.status,body:await r.json()};}return result;}''',[yesterday,page.evaluate('()=>todayKey()')])
            proof['server_days']=server_days
            server_correct=all(value['status']==200 and value['body'].get('ok') is True
                               and sum(item['calories'] for item in value['body']['items'])==20000 for value in server_days.values())
            page.locator('#master-nav button[onclick*="screen-dashboard"]').click()
            page.locator('.cb-kcal-pill').first.click();page.locator('#fd-date').click()
            write_json(output/'runtime-coverage.json',trace.finish(source,RESOURCES))
            checks=[]; targets={}
            for width in (241,301,376):
                ev,analysis=probe(page,source,output/str(width),case,width)
                labels=page.evaluate('''()=>Array.from(document.querySelectorAll('#cbCalGrid .cb-day-kcal')).filter(e=>e.textContent.trim()).map(e=>{
                    const r=document.createRange();r.selectNodeContents(e);const s=getComputedStyle(e);return {text:e.textContent.trim(),day:e.parentElement.dataset.date,
                    visible:e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})&&r.getClientRects().length>0,
                    font_size:parseFloat(s.fontSize)};})''')
                data={'labels_present':len(labels)==2 and all(label['visible'] and label['text']=='20000 kcal' for label in labels),
                      'overlaps':sum(issue['kind']=='text-overlap' for issue in analysis['issues']),
                      'server_values_correct':server_correct,'min_font_size':min((label['font_size'] for label in labels),default=0), 'labels':labels}
                case_checks=evaluate_case(case,data)
                targets[str(width)]={'analysis':analysis,'checks':case_checks};checks+=case_checks
            proof['checks']=checks
            return {'scenario':case,'requirements':[REQUIREMENTS[case]],'targets':targets},proof
        else:
            raise ValueError('Unknown case')
        captured=trace.finish(source,RESOURCES)
        write_json(output/'runtime-coverage.json',captured)
        checks=evaluate_case(case,data)
        checks[0]['runtime_trace']=captured['candidates']
        proof['checks']=checks
        dismiss(page);page.locator('#master-nav button[onclick*="screen-dashboard"]').click()
        ev,analysis=probe(page,source,output/'376',case)
        report={'scenario':case,'requirements':[REQUIREMENTS[case]],
                'targets':{'376':{'analysis':analysis,'checks':checks}}}
        if case=='invalid-food-queue':
            control_context=page.context.browser.new_context(viewport={'width':376,'height':743},timezone_id='Asia/Kuala_Lumpur')
            try:
                control_report,control_proof=run_case(control_context.new_page(),'food-upper-bound',source,output/'upper-bound-control')
            finally:
                control_context.close()
            proof['upper_bound_control']=control_proof
            proof['page_errors']+=control_proof['page_errors']
            checks.extend(control_proof['checks'])
            # This control tests persistence, not unrelated dashboard geometry at 20000.
            write_json(output/'upper-bound-control/repair-evidence.json',control_report)
            report['healthy_controls']=[{'case':'food-upper-bound','scope':'independent account business persistence',
                                         'checks':control_proof['checks'],
                                         'layout_evidence':'upper-bound-control/repair-evidence.json; outside primary layout scope'}]
        return report,proof
    except Exception as error:
        proof['error']=repr(error)
        raise
    finally:
        proof['finished_at']=timestamp()
        write_json(output/'proof.json',proof)
        page.unroute('http://127.0.0.1:8080/**',serve)


def main():
    from playwright.sync_api import sync_playwright
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case',choices=list(REQUIREMENTS),required=True)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(channel='chrome',headless=True)
        try:
            context=browser.new_context(viewport={'width':376,'height':743},timezone_id='Asia/Kuala_Lumpur')
            report,proof=run_case(context.new_page(),args.case,args.source.resolve(),args.out.resolve())
            write_json(args.out/'repair-evidence.json',report)
            print(json.dumps({'case':args.case,'checks':len(proof['checks']),
                              'passed':sum(check['passed'] for check in proof['checks']),'output':str(args.out)}))
        finally:
            browser.close()


if __name__=='__main__':
    main()
