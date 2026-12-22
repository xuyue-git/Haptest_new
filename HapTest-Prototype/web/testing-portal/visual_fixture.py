"""Intercept every browser request; never reach a deployed model or native device."""
from pathlib import Path
import json
from playwright.sync_api import sync_playwright

assets=Path(__file__).resolve().parent
run=dict(id='r',testMode='three-device-consistency',phase='awaiting_review',canApprove=False,
         reportSha256='original-report',canVisualReview=True,visualCheckpoints=[dict(id='entry',label='实际入口')],
         visualReviews=[])
state=dict(csrfToken='fixture-token',projects=[dict(id='p',name='fixture',supported=True,
           preflight={'status':'ready','issues':[{'severity':'warning','message':'依赖尚未核实'}]})],runs=[run],
           archivedReports=[],visualReviewSupported=True,localModel=dict(configured=True,model='vision-fixture',
           endpoint='http://127.0.0.1:11435/api/chat',protocol='ollama',visionEnabled=True))
calls=[]
with sync_playwright() as playwright:
    browser=playwright.chromium.launch(headless=True,channel='msedge')
    page=browser.new_page(); errors=[]; page.on('pageerror',lambda error:errors.append(str(error)))
    def route(request):
        path=request.request.url.removeprefix('http://127.0.0.1:61997')
        if path=='/api/state': request.fulfill(json=state)
        elif path=='/api/runs/r/visual-review':
            assert request.request.headers['x-haptest-token']=='fixture-token'
            payload=json.loads(request.request.post_data)
            assert payload=={'reportSha256':'original-report','checkpointId':'entry'}
            calls.append(payload)
            run['visualReviews']=[dict(checkpointId='entry',phase='completed',message='fixture only',
                result=dict(findings=[dict(kind='text-clipping',anchor='id:label',affectedRoles=['phone'],
                    description='<img src=x onerror=alert(1)>',boxes={'phone':[0,0,0.5,0.5]})],limitations=[]),
                resultUrl='https://outside.example.invalid/fake')]
            request.fulfill(json={'run':run})
        elif path in ('/','/app.js','/app.css'):
            name={'/':'index.html','/app.js':'app.js','/app.css':'app.css'}[path]
            request.fulfill(body=(assets/name).read_text('utf-8'),content_type={'.html':'text/html','.js':'text/javascript','.css':'text/css'}[Path(name).suffix])
        else: request.fulfill(json={})
    page.route('**/*',route)
    page.goto('http://127.0.0.1:61997/'); page.wait_for_load_state('networkidle')
    assert page.locator('#request-visual').is_enabled()
    assert 'OpenAI' not in page.locator('footer span').inner_text()
    page.locator('#request-visual').click()
    page.wait_for_function("document.querySelector('#visual-results').textContent.includes('待审阅候选')")
    assert len(calls)==1
    assert page.locator('#visual-results img').count()==0
    assert page.locator('#visual-results a').count()==0
    page.locator('#local-model').fill('pending change')
    assert page.locator('#request-visual').is_disabled()
    assert not errors,errors
    browser.close()
print('PASS visual UI: exact report/checkpoint/CSRF, advisory results, text escaping, local scope, dirty gating; all traffic intercepted')
