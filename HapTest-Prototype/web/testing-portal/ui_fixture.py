from pathlib import Path
from playwright.sync_api import sync_playwright
import json
root=Path('web/testing-portal')
state={'csrfToken':'fixture','projects':[{'id':'p','name':'Fixture','supported':True,'preflight':{'status':'ready','issues':[]},'sourceDownloadUrl':'/source.zip?token=project-fixture'}],'runs':[{'id':'r','testMode':'three-device-consistency','phase':'awaiting_review','canApprove':True,'reportSha256':'abc','sourceDownloadUrl':'/run.zip?token=run-fixture'}],'archivedReports':[],'localModel':{'configured':True,'model':'fixture','endpoint':'http://127.0.0.1:11435/api/chat','protocol':'ollama'}}
with sync_playwright() as p:
 b=p.chromium.launch(headless=True, channel="msedge");page=b.new_page();errors=[];page.on('pageerror',lambda e: errors.append(str(e)))
 def route(r):
  path=r.request.url.split('http://127.0.0.1:61999')[-1]
  if path=='/api/state':r.fulfill(json=state)
  elif path in ['/','/app.js','/app.css']:r.fulfill(body=(root/({'/':'index.html','/app.js':'app.js','/app.css':'app.css'}[path])).read_text(encoding='utf-8'),content_type={'/':'text/html','/app.js':'text/javascript','/app.css':'text/css'}[path])
  else:r.fulfill(json={'check':{'ok':True}})
 page.route('**/*',route);page.goto('http://127.0.0.1:61999/');page.wait_for_load_state('networkidle');assert page.locator('#approve-report').is_enabled();assert page.locator('#local-panel').is_visible();assert page.locator('#run-download').is_visible();assert page.locator('#run-download').get_attribute('href').endswith('/run.zip?token=run-fixture');assert page.locator('#project-download').get_attribute('href').endswith('/source.zip?token=project-fixture');assert '本地模型' in page.locator('#approve-report').inner_text();assert 'GPT' not in page.locator('#review-message').inner_text();page.locator('#local-model').fill('changed');assert page.locator('#approve-report').is_disabled();assert not errors,errors
 assert '尚未验证' in page.locator('#source-status').inner_text()
 state['runs'][0]['acceptance']={'accepted':True}
 page.evaluate('refresh()')
 assert '复测校验通过' in page.locator('#source-status').inner_text()
 state['runs'][0]['acceptance']={'accepted':False,'guards':{'same_plan':False}}
 page.evaluate('refresh()')
 assert '复测校验未通过' in page.locator('#source-status').inner_text()
 assert 'same_plan' in page.locator('#source-status').inner_text()
 assert not errors,errors
 b.close()
print('PASS isolated browser: local config, dynamic approval, pending gating, source links, no JS errors')

