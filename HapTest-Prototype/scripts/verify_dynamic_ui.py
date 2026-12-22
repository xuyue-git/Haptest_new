"""Isolated browser fixture: no real source upload, native test or model requests."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=ROOT / 'out/dynamic-ui-20261022')
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    state = {'projects': [{'id': 'fixture', 'name': 'Weather fixture', 'supported': True, 'fileCount': 5}],
             'runs': [{'id': 'old', 'projectName': 'Legacy fixed tasks', 'testMode': 'phone',
                       'phase': 'awaiting_review', 'checks': [{'id': 'N01-create-save-reopen', 'status': 'passed'}]}],
             'archivedReports': [], 'activeRunId': None, 'csrfToken': 'isolated-fixture', 'model': None}
    requests, errors = [], []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            requests.append(self.path)
            if self.path == '/api/state':
                raw, mime = json.dumps(state).encode(), 'application/json'
            elif self.path in ('/', '/app.js', '/app.css'):
                file = ROOT / 'web/testing-portal' / ('index.html' if self.path == '/' else self.path[1:])
                raw = file.read_bytes(); mime = {'/': 'text/html', '/app.js': 'text/javascript', '/app.css': 'text/css'}[self.path]
            else:
                self.send_error(404); return
            self.send_response(200); self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_POST(self):
            requests.append('POST ' + self.path); self.send_error(405)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='msedge', headless=True)
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(f'http://127.0.0.1:{server.server_port}/', wait_until='networkidle')
                assert page.locator('#test-mode').input_value() == 'three-device-consistency'
                assert page.locator('#run-content').is_hidden(), 'Legacy eight tasks must not be auto-selected in dynamic mode'
                assert not page.locator('.model-panel').is_visible()
                state['runs'].append({'id': 'dynamic', 'projectName': 'Weather', 'testMode': 'three-device-consistency',
                    'phase': 'error', 'coverage': {'all_pages_tested': False, 'unexplored': [{'label': 'Delete', 'reason': 'unsafe'}]},
                    'checks': [{'id': 'weather-temperature', 'name': '天气页：温度文字', 'status': 'passed'},
                               {'id': 'weather-settings', 'name': '天气页：设置入口', 'status': 'failed'},
                               {'id': 'weather-unknown', 'name': '天气页：无标签控件', 'status': 'error'}],
                    'threeDevices': {role: {'target': 'fixture only'} for role in ('phone', 'tablet', '2in1')}})
                page.evaluate('refresh()')
                assert page.locator('#run-select').input_value() == 'dynamic'
                assert page.locator('#checks-body tr').count() == 3
                assert page.locator('#check-count').inner_text() == '1 / 3 一致'
                assert '创建保存重开' not in page.locator('#checks-body').inner_text()
                assert page.locator('#three-device-grid section').count() == 3
                page.screenshot(path=str(args.out / 'desktop.png'), full_page=True)
                page.set_viewport_size({'width': 390, 'height': 844})
                page.screenshot(path=str(args.out / 'narrow.png'), full_page=True)
                assert not errors, errors
                assert not any('/api/model' in request or request.startswith('POST ') for request in requests)
            finally:
                browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)
    result = {'status': 'passed', 'dynamic_checks': 3, 'legacy_auto_selected': False,
              'model_or_native_requests': 0, 'page_errors': errors}
    (args.out / 'verification.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__': main()
