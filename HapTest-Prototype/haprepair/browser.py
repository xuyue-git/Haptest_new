"""Actual browser measurements. This is not HarmonyOS device validation."""
from __future__ import annotations

import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import urllib.parse
import urllib.request
import threading

from .evidence import timestamp, write_json


def capture_web(url: str, output: Path, scenario: str, width: int = 390, height: int = 844,
                actions: list[dict] | None = None, checks: list[dict] | None = None,
                channel: str = 'chrome') -> dict:
    from playwright.sync_api import sync_playwright
    if urllib.parse.urlsplit(url).scheme not in ('http', 'https', 'file'):
        raise ValueError('Expected http, https or file URL')
    if not 200 <= width <= 4000 or not 200 <= height <= 4000 or not scenario.strip():
        raise ValueError('Viewport must be 200..4000 pixels with a nonempty scenario')
    if urllib.parse.urlsplit(url).scheme == 'file':
        parts = urllib.parse.urlsplit(url)
        if parts.netloc not in ('', 'localhost'):
            raise ValueError('Only local file URLs are supported')
        source = Path(urllib.request.url2pathname(parts.path)).resolve()
        if not source.is_file():
            raise ValueError('Local page does not exist')
        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(source.parent), **kwargs)

            def log_message(self, *_args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Same-origin HTTP makes linked CSSOM readable without disabling browser security.
            served = f'http://127.0.0.1:{server.server_port}/' + urllib.parse.quote(source.name)
            evidence = capture_web(served, output, scenario, width, height, actions, checks, channel)
            evidence['local_page_transport'] = 'temporary-loopback-http'
            write_json(output / 'evidence.json', evidence)
            return evidence
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
    actions, checks = actions or [], checks or []
    output.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=channel if channel != 'chromium' else None, headless=True)
        try:
            context = browser.new_context(viewport={'width': width, 'height': height}, device_scale_factor=1,
                                          locale='zh-CN', timezone_id='UTC', reduced_motion='reduce')
            page = context.new_page()
            page.set_default_timeout(5000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(url, wait_until='load', timeout=30000)
            for step in actions:
                run_step(page, step, assertions_only=False)
            page.evaluate('() => document.fonts.ready')
            page.add_style_tag(content='*, *::before, *::after {animation:none!important;transition:none!important;caret-color:transparent!important}')
            page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            evidence = page.evaluate(Path(__file__).with_name('probe.js').read_text(encoding='utf-8'),
                                     {'sourceDocument': urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit('/', 1)[-1]) or None})
            page.screenshot(path=str(output / 'screenshot.png'), full_page=False)
            results = []
            for step in checks:
                try:
                    run_step(page, step, assertions_only=False)
                    results.append(dict(step, passed=True))
                except Exception as error:
                    results.append(dict(step, passed=False, error=str(error)[:500]))
            evidence.update(schema=1, scenario=scenario, producer='playwright-chromium', captured_at=timestamp(),
                            browser_version=browser.version, screenshot='screenshot.png',
                            capabilities=['geometry', 'text', 'text-metrics', 'hit-test'], page_errors=errors,
                            checks=results, actions_sha256=hashlib.sha256(json.dumps(actions, sort_keys=True).encode()).hexdigest(),
                            warnings=['Browser viewport emulation is not Android/HarmonyOS hardware evidence.',
                                      'Clipping checks cover leaf text own clipping box; intentional ellipsis needs review.',
                                      'Occlusion uses center-point hit testing inside viewport; no iframe/shadow DOM traversal.',
                                      'Geometry is captured before functional checks; checks may change the page.',
                                      'Matched CSS rules are active selector matches, not a complete specificity/layer resolution.'] + evidence.get('css_warnings', []))
            write_json(output / 'evidence.json', evidence)
            return evidence
        finally:
            browser.close()


def run_step(page, step: dict, assertions_only: bool) -> None:
    action = step.get('action')
    if assertions_only and not str(action).startswith('assert_'):
        raise ValueError('Expected assertion')
    locator = page.locator(step['selector'])
    if action == 'click':
        locator.click()
    elif action == 'fill':
        locator.fill(step['value'])
    elif action == 'select':
        locator.select_option(step['value'])
    elif action == 'wait_visible':
        locator.wait_for(state='visible')
    elif action == 'assert_visible':
        from playwright.sync_api import expect
        expect(locator).to_be_visible()
    elif action == 'assert_in_viewport':
        from playwright.sync_api import expect
        expect(locator).to_be_in_viewport(ratio=1)
    elif action == 'assert_text':
        from playwright.sync_api import expect
        expect(locator).to_have_text(step['value'])
    else:
        raise ValueError(f'Unsupported action: {action}')
