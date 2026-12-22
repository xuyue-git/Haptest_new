"""Intercepted browser workflow: explicit candidate choice and separate replay confirmation."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

assets = Path(__file__).resolve().parent
review = dict(id='v'+'a'*16, checkpointId='entry', phase='completed', canRepair=True,
    result=dict(findings=[dict(id='candidate', kind='text-clipping', anchor='id:title',
        affectedRoles=['phone'], description='<script>bad()</script>', boxes={'phone':[0,0,.5,.5]})], limitations=[]))
run = dict(id='r', projectId='p', testMode='three-device-consistency', phase='awaiting_review',
    reportSha256='baseline', canApprove=False, canVisualReview=True,
    visualCheckpoints=[dict(id='entry',label='入口')], visualReviews=[review])
state = dict(csrfToken='fixture', projects=[dict(id='p',name='app',supported=True,
    preflight=dict(status='ready',issues=[]))], runs=[run], archivedReports=[],
    consistencyExecutionModes=['sequential','parallel'], visualReviewSupported=True,
    localModel=dict(configured=True,model='local',protocol='ollama',
                    endpoint='http://127.0.0.1:11435/api/chat',visionEnabled=True))
calls, errors = [], []
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, channel='msedge')
    page = browser.new_page(); page.on('pageerror', lambda e:errors.append(str(e)))
    def route(r):
        path = r.request.url.removeprefix('http://127.0.0.1:61997')
        if path == '/api/state': return r.fulfill(json=state)
        if path in ('/api/runs/r/approve','/api/runs/child/confirm-visual-fix'):
            assert r.request.headers['x-haptest-token'] == 'fixture'
            payload = json.loads(r.request.post_data); calls.append((path,payload))
            if path.endswith('/approve'):
                assert payload == dict(reportSha256='baseline', visual=dict(reviewId=review['id'],candidateIds=['candidate']))
                run.update(phase='repair_started',responseRunId='child')
                review['canRepair'] = False
                child = dict(id='child',projectId='p',parentRunId='r',phase='awaiting_review',
                    testMode='three-device-consistency',reportSha256='replay',canVisualReview=True,
                    visualRepairPending=True,visualCheckpoints=run['visualCheckpoints'],
                    acceptance=dict(accepted=False,guards=dict(visual_human_review=False)),
                    visualReviews=[dict(id='v'+'b'*16,checkpointId='entry',phase='completed',
                        canConfirmFix=True,result=dict(findings=[],limitations=['fixture only']))])
                state['runs'].append(child)
                return r.fulfill(json={'run':run})
            assert payload == dict(reportSha256='replay',reviewId='v'+'b'*16)
            child = state['runs'][-1]; child.update(acceptance=dict(accepted=True),visualRepairPending=False)
            child['visualReviews'][0]['canConfirmFix'] = False
            return r.fulfill(json={'run':child})
        if path in ('/','/app.js','/app.css'):
            name = {'/':'index.html','/app.js':'app.js','/app.css':'app.css'}[path]
            return r.fulfill(body=(assets/name).read_text('utf-8'), content_type={'.html':'text/html','.js':'text/javascript','.css':'text/css'}[Path(name).suffix])
        return r.fulfill(json={})
    page.route('**/*',route)
    page.goto('http://127.0.0.1:61997/'); page.wait_for_load_state('networkidle')
    button = page.get_by_role('button',name='按已确认候选生成隔离补丁并复测')
    assert button.is_disabled()
    assert page.locator('#visual-results script').count() == 0
    page.locator('#visual-results input[type=checkbox]').check()
    assert button.is_enabled()
    button.click()
    page.wait_for_function("document.querySelector('#run-select option[value=child]') !== null")
    page.select_option('#run-select','child')
    page.get_by_role('button',name='已检查复测三张原图，确认视觉差异已修复').click()
    page.wait_for_function("!document.querySelector('#visual-results').textContent.includes('已检查复测三张原图')")
    assert len(calls) == 2 and not errors, errors
    browser.close()
print('PASS visual repair UI: nonempty human selection, report/CSRF binding, independent replay confirmation, escaped text; all traffic intercepted')
