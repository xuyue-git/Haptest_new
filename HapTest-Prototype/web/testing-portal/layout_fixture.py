"""Browser fixture for the layout panel, fed with a real recorded report. No model, device or source operation."""
import json
from pathlib import Path
import sys

sys.path.insert(0, '.')
from haprepair.layout_consistency import ROLES, inspect_layout
from haprepair.layout_report import build_layout_report
from haprepair.layout_spacing import compare_spacing, inspect_spacing
from playwright.sync_api import sync_playwright

root, run = Path('web/testing-portal'), Path('out/portal-runs/rd5f54fa01a964dde/consistency')
report = build_layout_report(run)
layout = dict({k: report[k] for k in ('verdict', 'controls', 'counts', 'scope')}, url='/artifacts/r1/consistency/layout.json',
              findings=[c for p in report['checkpoints'] for c in p['checks'] if c['status'] in ('failed', 'review', 'error')])
# The recorded run has no touching buttons, so one recorded phone page with them stands in for all three devices.
touching = json.loads(Path('tests/fixtures/native-layout/editor-phone-touching.json').read_text('utf-8'))
spaced = inspect_spacing(touching, inspect_layout(touching, 'cn.lancenas.joplinhap.haptest20261217model'))
layout['findings'] += compare_spacing('编辑', {role: spaced for role in ROLES})
layout['counts'] = dict(layout['counts'], review=layout['counts']['review']+1)
record = dict(id='r1', projectId='p', projectName='Fixture', testMode='three-device-consistency', executionMode='sequential',
              phase='awaiting_review', checks=[], threeDevices={}, steps=[], coverage={}, layout=layout)
state = dict(csrfToken='fixture', projects=[dict(id='p', name='Fixture', supported=True, preflight=dict(status='ready', issues=[]))],
             runs=[record], archivedReports=[], activeRunId=None, localModel=dict(configured=False), consistencyExecutionModes=['sequential'])
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True, channel='msedge')
    page, errors = browser.new_page(viewport=dict(width=1280, height=900)), []
    page.on('pageerror', lambda error: errors.append(str(error)))

    def route(request):
        path = request.request.url.split('http://127.0.0.1:61999')[-1]
        files = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/app.css': ('app.css', 'text/css')}
        if path == '/api/state':
            request.fulfill(json=state)
        elif path in files:
            request.fulfill(body=(root / files[path][0]).read_text('utf-8'), content_type=files[path][1])
        else:
            request.fulfill(json={})
    page.route('**/*', route)
    page.goto('http://127.0.0.1:61999/')
    page.wait_for_selector('#layout-panel:not([hidden])')
    summary, rows = page.locator('#layout-summary').inner_text(), page.locator('#layout-findings li').all_inner_texts()
    assert '57 个控件' in summary and '2 项异常' in summary and '2 项需人工判断' in summary, summary
    assert len(rows) == 4 and all('手机、平板、电脑的按钮上看不到完整文字' in row for row in rows[:2]), rows
    assert '平板在屏幕外，需滚动' in rows[2] and '手机完整可见' in rows[2], rows
    assert rows[3].startswith('待判断 · 编辑 · B、I、S、H') and '手机、平板、电脑的这些按钮紧贴在一起' in rows[3], rows
    if len(sys.argv) > 1:
        page.locator('#layout-panel').screenshot(path=sys.argv[1])
    del record['layout']
    page.evaluate('refresh()')
    page.wait_for_selector('#layout-panel', state='hidden')
    assert not errors, errors
    browser.close()
print(json.dumps(dict(summary=summary, rows=rows, pageErrors=errors), ensure_ascii=False))
