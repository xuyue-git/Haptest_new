"""Unchanged upstream apps, real UI operations and predeclared healthy controls."""
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Thread
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from stage4_protocol import case_passed,REQUIREMENTS
from haprepair.analysis import analyze
from haprepair.evidence import write_json,timestamp
from haprepair.functional import FunctionTrace
from haprepair.pipeline import tree_hashes


@contextmanager
def serve(source,port=0):
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self,*_args):pass
    server=ThreadingHTTPServer(('127.0.0.1',port),partial(Handler,directory=str(source)))
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f'http://127.0.0.1:{server.server_port}'
    finally:server.shutdown();server.server_close();thread.join(timeout=5)


def todo_state(page):
    return page.evaluate('''() => ({master:document.querySelector('.toggle-all').checked,
        tasks:Array.from(document.querySelectorAll('.todo-list li')).map(n=>({text:n.querySelector('label').textContent,completed:n.classList.contains('completed')})),
        mainHidden:getComputedStyle(document.querySelector('.main')).display==='none',
        footerHidden:getComputedStyle(document.querySelector('.footer')).display==='none'})''')


def expense_state(page):
    return page.evaluate('''() => ({stored:JSON.parse(localStorage.getItem('expense-tracker-data')||'[]'),
        rows:Array.from(document.querySelectorAll('#expense-table-body tr')).map(n=>Array.from(n.querySelectorAll('td')).map(e=>e.textContent)),
        total:document.querySelector('#total-amount').textContent,
        chart:typeof Chart==='function' && !!Chart.getChart(document.querySelector('canvas')),
        outerWidth:document.documentElement.scrollWidth,width:innerWidth})''')


def add_expense(page,text='Normal expense',amount='12.34',date='2026-01-15',category='Food'):
    for selector,value in (('#description',text),('#amount',amount),('#date',date)):page.locator(selector).fill(value)
    page.locator('#category').select_option(category);page.locator('button[type=submit]').click()


def expense_controls(page):
    original=expense_state(page)
    headers=page.locator('thead th').all_text_contents()
    page.reload();reloaded=expense_state(page)
    page.locator('#filter-category').select_option('Bills');filtered=expense_state(page)
    page.locator('#filter-category').select_option('All')
    page.once('dialog',lambda dialog:dialog.dismiss());page.locator('.btn-delete').first.click()
    canceled=expense_state(page)
    page.once('dialog',lambda dialog:dialog.accept());page.locator('.btn-delete').first.click()
    deleted=expense_state(page)
    add_expense(page,text='Negative control',amount='-1')
    negative=expense_state(page)
    return (headers==['Description','Category','Date','Amount (₹)','Action'] and reloaded['stored']==original['stored'] and reloaded['rows']==original['rows'] and reloaded['chart']
            and filtered['total']=='0.00' and len(filtered['stored'])==len(original['stored'])
            and canceled['stored']==original['stored'] and not deleted['stored']
            and not negative['stored'] and deleted['total']=='0.00')


def capture(page,source,folder,case,trace,data):
    folder.mkdir(parents=True)
    page.evaluate('() => document.fonts.ready')
    ev=page.evaluate((ROOT/'haprepair/probe.js').read_text(encoding='utf-8'),
        {'sourceDocument':'index.html','textGroups':{'layout-containers':'.grid > .card'} if case=='expense-responsive' else {}})
    ev.update(schema=1,scenario=case,producer='playwright-chromium',capabilities=['geometry','text','text-metrics','hit-test'])
    raw=analyze(ev,source);scoped=dict(raw)
    # Functional cases retain unrelated layout observations on disk but only diagnose their declared business failure.
    scoped['issues']=[i for i in raw['issues'] if i['kind']=='horizontal-overflow' and
        any(n['key']==i['node'] and 'layout-containers' in n.get('text_groups',[]) for n in ev['nodes'])] if case=='expense-responsive' else []
    coverage=trace.finish(source,{urlsplit(page.url).path.rsplit('/',1)[0]+'/'+p.name:p.name for p in source.glob('*.js')})
    check={'id':case,'action':'assert_business','requirement':REQUIREMENTS[case],
           'expected':REQUIREMENTS[case],'actual':data,'passed':case_passed(case,data),'runtime_trace':coverage['candidates']}
    if case=='expense-responsive':check['diagnostic_kind']='horizontal-overflow'
    write_json(folder/'evidence.json',ev);write_json(folder/'raw-analysis.json',raw)
    write_json(folder/'analysis.json',scoped);write_json(folder/'trace.json',coverage)
    write_json(folder/'check.json',check);page.screenshot(path=str(folder/'screenshot.png'))
    return {'analysis':scoped,'checks':[check]}


@contextmanager
def preserve_case(output,report,proof,source,original):
    try:yield
    except Exception as error:
        proof['error']=repr(error);raise
    finally:
        proof.update(completed_at=timestamp(),source_unchanged=original==tree_hashes(source))
        write_json(output/'report.json',report);write_json(output/'proof.json',proof)


def run_case(browser,spec,source,output):
    if output.exists():raise ValueError('Fresh case output required')
    output.mkdir(parents=True)
    original=tree_hashes(source)
    report={'scenario':spec['id'],'requirements':REQUIREMENTS[spec['id']],'targets':{}}
    proof={'started_at':timestamp(),'checks':[],'page_errors':[],'source_before':original,
           'scope':'Real Chrome UI; no native-device acceptance, no source fault injection'}
    configs=[('Pacific/Honolulu',376),('UTC',376),('Asia/Kuala_Lumpur',376)] if spec['id']=='expense-date' else [('UTC',w) for w in (320,376,768)] if spec['id']=='expense-responsive' else [('UTC',376)]
    with preserve_case(output,report,proof,source,original),serve(source) as base:
        for zone,width in configs:
            context=browser.new_context(viewport={'width':width,'height':743},timezone_id=zone,locale='en-IN',reduced_motion='reduce')
            def network(route):
                if route.request.url=='https://cdn.jsdelivr.net/npm/chart.js':
                    route.fulfill(path=str(ROOT/'out/stage4-vendor-20261008/chart.js'),content_type='application/javascript')
                elif urlsplit(route.request.url).netloc==urlsplit(base).netloc:route.continue_()
                else:route.abort()
            context.route('**/*',network)
            page=context.new_page();page.set_default_timeout(5000)
            page.on('pageerror',lambda error:proof['page_errors'].append(str(error)))
            target=zone.replace('/','-')+'-'+str(width)
            try:
                page.goto(base+'/index.html');trace=FunctionTrace(page)
                if spec['id']=='todo-bulk-keyboard':
                    for text in ('Keyboard task one','Keyboard task two'):
                        page.locator('.new-todo').fill(text);page.locator('.new-todo').press('Enter')
                    page.keyboard.press('Tab')
                    focused=page.evaluate("document.activeElement.matches('.toggle-all')")
                    page.keyboard.press('Space');first=todo_state(page)
                    page.keyboard.press('Space');second=todo_state(page)
                    page.locator('.toggle-all-label').click();pointer=todo_state(page)
                    page.locator('.todo-list .toggle').first.click();individual=todo_state(page)
                    page.locator('a[href="#/completed"]').click()
                    page.locator('a[href="#/completed"].selected').wait_for()
                    completed_count=page.locator('.todo-list li').count()
                    page.locator('a[href="#/active"]').click()
                    page.locator('a[href="#/active"].selected').wait_for()
                    active_count=page.locator('.todo-list li').count()
                    data={'keyboard_completed':focused and first['master'] and all(t['completed'] for t in first['tasks']) and len(first['tasks'])==2,
                          'keyboard_reverted':not second['master'] and len(second['tasks'])==2 and not any(t['completed'] for t in second['tasks']),
                          'pointer_control':pointer['master'] and len(pointer['tasks'])==2 and all(t['completed'] for t in pointer['tasks']),
                          'individual_control':len(individual['tasks'])==2 and not individual['tasks'][0]['completed'] and individual['tasks'][1]['completed'] and completed_count==1 and active_count==1,
                          'before_second_space':first,'after_second_space':second,'after_pointer':pointer,
                          'individual_state':individual,'completed_count':completed_count,'active_count':active_count}
                elif spec['id']=='todo-clear-toggle':
                    page.locator('.new-todo').fill('Task one');page.locator('.new-todo').press('Enter')
                    page.locator('.toggle-all-label').click();complete=todo_state(page)
                    page.locator('.clear-completed').click();empty=todo_state(page)
                    for text in ('Keep active','Clear completed'):
                        page.locator('.new-todo').fill(text);page.locator('.new-todo').press('Enter')
                    page.locator('.todo-list .toggle').last.click();page.locator('.clear-completed').click();mixed=todo_state(page)
                    data={'empty':not empty['tasks'],'master_unchecked':not empty['master'],
                          'main_hidden':empty['mainHidden'] and empty['footerHidden'],
                          'controls_ok':complete['master'] and complete['tasks'][0]['completed'] and len(mixed['tasks'])==1 and mixed['tasks'][0]=={'text':'Keep active','completed':False},
                          'after_clear':empty,'mixed_control':mixed}
                else:
                    empty_width=expense_state(page)['outerWidth']
                    add_expense(page,text='Literal <b>expense</b>')
                    normal=expense_state(page)
                    if spec['id']=='expense-date':
                        data={'selected_date':'2026-01-15','expected_date':'15 Jan 2026',
                              'stored_date':normal['stored'][0]['date'],'displayed_date':normal['rows'][0][2]}
                    else:
                        boundaries=page.evaluate('''() => ({documentUnclipped:![document.body,document.documentElement].some(n=>['hidden','clip'].includes(getComputedStyle(n).overflowX)),
                            cardsFit:Array.from(document.querySelectorAll('.grid>.card')).every(n=>{const r=n.getBoundingClientRect();return r.left>=0 && r.right<=innerWidth+0.5;})})''')
                        data={'outer_width':max(empty_width,normal['outerWidth']),'viewport_width':width,**boundaries}
                    # Capture before destructive controls, then attach their results to the same check.
                    data['controls_ok']=False
                    report['targets'][target]=capture(page,source,output/target,spec['id'],trace,data)
                    controls=expense_controls(page)
                    if spec['id']=='expense-date':
                        add_expense(page,date='2024-02-29');leap=expense_state(page)
                        data['leap_date_correct']=leap['rows'][0][2]=='29 Feb 2024' and leap['stored'][0]['date']=='2024-02-29'
                        data['leap_displayed_date']=leap['rows'][0][2]
                    controls=controls and normal['rows'][0][0]=='Literal <b>expense</b>' and normal['total']=='12.34' and normal['chart']
                    if spec['id']=='expense-responsive':controls=controls and data['documentUnclipped']
                    data['controls_ok']=controls
                    check=report['targets'][target]['checks'][0];check.update(actual=data,passed=case_passed(spec['id'],data))
                    write_json(output/target/'check.json',check)
                    proof['checks'].append(check)
                    continue
                report['targets'][target]=capture(page,source,output/target,spec['id'],trace,data)
                proof['checks'].extend(report['targets'][target]['checks'])
            finally:context.close()
    return report,proof
