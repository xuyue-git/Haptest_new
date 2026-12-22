"""Browser fixture: every request intercepted, no model/device/source operations."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

root=Path('web/testing-portal')
state=dict(csrfToken='fixture',projects=[dict(id='p',name='Fixture',supported=True,
    preflight=dict(status='ready',issues=[]))],runs=[],archivedReports=[],activeRunId=None,
    localModel=dict(configured=False),consistencyExecutionModes=['sequential','parallel'])
posts=[]
with sync_playwright() as playwright:
    browser=playwright.chromium.launch(headless=True,channel='msedge')
    page=browser.new_page();errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    def route(request):
        path=request.request.url.split('http://127.0.0.1:61999')[-1]
        if path=='/api/state':request.fulfill(json=state)
        elif path in ('/','/app.js','/app.css'):
            file={'/':'index.html','/app.js':'app.js','/app.css':'app.css'}[path]
            request.fulfill(body=(root/file).read_text('utf-8'),content_type={
                '/':'text/html','/app.js':'text/javascript','/app.css':'text/css'}[path])
        elif path=='/api/runs' and request.request.method=='POST':
            payload=request.request.post_data_json;posts.append(payload)
            run=dict(id='r'+str(len(posts)),projectId='p',projectName='Fixture',testMode=payload['testMode'],
                     executionMode=payload['executionMode'],phase='awaiting_review',checks=[])
            state['runs'].append(run);request.fulfill(json=dict(run=run))
        else:request.fulfill(json={})
    page.route('**/*',route)
    page.goto('http://127.0.0.1:61999/');page.wait_for_load_state('networkidle')
    assert page.locator('#execution-mode').input_value()=='sequential'
    assert '逐台' in page.locator('#test-disclosure').inner_text()
    page.locator('#start-test').click()
    page.wait_for_function("document.querySelector('#run-select').value === 'r1'")
    assert posts[-1]['executionMode']=='sequential'
    assert '非同时' in page.locator('#review-message').inner_text()
    page.locator('#execution-mode').select_option('parallel')
    page.locator('#start-test').click()
    page.wait_for_function("document.querySelector('#run-select').value === 'r2'")
    assert posts[-1]['executionMode']=='parallel'
    assert '并行' in page.locator('#review-message').inner_text()
    page.locator('#execution-mode').select_option('sequential')
    state['consistencyExecutionModes']=[]
    page.evaluate('refresh()')
    page.wait_for_function("document.querySelector('#start-test').disabled")
    state['consistencyExecutionModes']=['sequential','parallel'];state['activeRunId']='r2'
    page.evaluate('refresh()')
    page.wait_for_function("document.querySelector('#execution-mode').disabled")
    assert not errors,errors
    browser.close()
print(json.dumps(dict(defaultSequential=True,parallelSelectable=True,postModes=[p['executionMode'] for p in posts],
                      oldBackendBlocked=True,busySelectorLocked=True,pageErrors=errors,realOperations=0)))
