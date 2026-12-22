"""Attach to a live debug page without opening, navigating or resizing it."""
from __future__ import annotations

from contextlib import contextmanager
import json
import math
from pathlib import Path
import re
import socket
import urllib.parse

from .browser import run_step
from .devices import run_command
from .evidence import timestamp, write_json
from .repair import digest


def select_page(pages: list, page_url: str):
    matches = [page for page in pages if page.url == page_url]
    if len(matches) != 1:
        raise ValueError(f'Expected exactly one page matching the full URL; found {len(matches)}')
    return matches[0]


def select_socket(unix_sockets: str, pid_output: str) -> str:
    pids = pid_output.split()
    if not pids or not all(re.fullmatch(r'[1-9][0-9]*',pid) for pid in pids):
        raise ValueError('Could not identify the running application PID')
    names = {line.split()[-1].lstrip('@') for line in unix_sockets.splitlines() if line.split()}
    found = sorted(name for name in names if name in {'webview_devtools_remote_'+pid for pid in pids})
    if len(found) != 1:
        raise ValueError('Expected exactly one debug WebView socket for the current application PID')
    return found[0]


def connect_cdp(chromium, endpoint: str, *, preserve_browser_defaults: bool = False):
    options = {'timeout':15000}
    if preserve_browser_defaults:
        options['no_defaults'] = True
    try:
        return chromium.connect_over_cdp(endpoint, **options)
    except TypeError as error:
        if preserve_browser_defaults and 'no_defaults' in str(error):
            raise RuntimeError('Preserving WebView defaults requires Playwright >=1.60; use the isolated Android runtime') from error
        raise


def capture_cdp(endpoint: str, page_url: str, output: Path, scenario: str, state_token: str,
                actions: list | None = None, checks: list | None = None, *, source_document: str | None = None,
                native_tap=None, native_frame: dict | None = None, expected_stylesheets: list | None = None,
                before_measurement=None, preserve_browser_defaults: bool = False) -> dict:
    parts = urllib.parse.urlsplit(endpoint)
    if parts.scheme not in ('http','ws') or parts.hostname not in ('127.0.0.1','localhost','::1') or parts.username or parts.password:
        raise ValueError('CDP must be an explicit loopback HTTP/WS endpoint')
    if not scenario or not state_token or not page_url:
        raise ValueError('Scenario, fixed state token and exact page URL required')
    if output.exists() and any(output.iterdir()):
        raise ValueError('Choose an empty capture directory')
    actions, checks = actions or [], checks or []
    output.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    errors = []
    with sync_playwright() as p:
        browser = connect_cdp(p.chromium, endpoint, preserve_browser_defaults=preserve_browser_defaults)
        try:
            page = select_page([page for context in browser.contexts for page in context.pages],page_url)
            page.set_default_timeout(5000)
            page.on('pageerror',lambda error: errors.append(str(error)))
            provenance = verify_loaded_styles(page,expected_stylesheets) if expected_stylesheets else []
            for action in actions:
                run_step(page,action,False)
            if before_measurement is not None:
                before_measurement()
            page.evaluate('() => document.fonts.ready')
            page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            evidence = page.evaluate(Path(__file__).with_name('probe.js').read_text(encoding='utf-8'),
                                     {'sourceDocument': source_document,
                                      'sourceStylesheets':{item['path']:item['source'] for item in expected_stylesheets or [] if item.get('path')}})
            if native_tap is not None:
                evidence['native_input_validation'] = probe_native_input(page, evidence, native_tap, native_frame)
            visual = evidence.get('visual_viewport',{})
            page.screenshot(path=str(output/'screenshot.png'),full_page=False,
                            clip={'x':visual.get('offset_left',0),'y':visual.get('offset_top',0),**evidence['viewport']})
            measured_at=timestamp()
            results = []
            for check in checks:
                result = dict(check,passed=False)
                try:
                    run_step(page,check,True)
                    result['passed']=True
                except Exception as error:
                    result['error']=str(error)[:500]
                results.append(result)
            evidence.update(schema=1,scenario=scenario,state_token=state_token,producer='cdp-attached',
                captured_at=timestamp(),measured_at=measured_at,screenshot='screenshot.png',page_url=page_url,
                source_document=source_document,
                stylesheet_provenance=provenance,
                checks=results,page_errors=errors,browser_version=browser.version,
                actions_sha256=digest(json.dumps(actions,sort_keys=True).encode()),
                cdp_preserve_browser_defaults=preserve_browser_defaults,
                capabilities=['geometry','text','text-metrics','hit-test'],
                validation_scope='cdp-endpoint-only',
                warnings=['CDP endpoint alone does not prove Android/HarmonyOS device origin.',
                          'DOM hit testing does not detect native overlays or a rotated native Web container.',
                          'Runtime errors before attachment are not observable.',
                          'No navigation, viewport emulation or application CSS changes were performed.',
                          'Measurements precede assertion checks; asynchronous application updates can still change state.'])
            write_json(output/'evidence.json',evidence)
            return evidence
        finally:
            # For a connected browser, close disconnects our client; never close remote pages/contexts.
            browser.close()


def verify_loaded_styles(page, expectations: list) -> list:
    measured = page.evaluate('''expectations => expectations.map(expected => {
      const sheets = [...document.styleSheets].filter(sheet => expected.path
        ? sheet.href && new URL(sheet.href).pathname === expected.path : !sheet.href);
      const sheet = expected.path ? (sheets.length === 1 ? sheets[0] : null) : sheets[expected.inline_index];
      const canonical = new CSSStyleSheet(); canonical.replaceSync(expected.content);
      const expectedRules = [...canonical.cssRules].map(rule=>rule.cssText);
      const actualRules = sheet ? [...sheet.cssRules].map(rule=>rule.cssText) : null;
      return {source:expected.source, source_sha256:expected.source_sha256,
              expected_rules:expectedRules, actual_rules:actualRules,
              passed:sheet !== null && sheet !== undefined && !sheet.disabled &&
                (!sheet.media.mediaText || matchMedia(sheet.media.mediaText).matches) &&
                JSON.stringify(actualRules) === JSON.stringify(expectedRules)};
    })''',expectations)
    result = [{key:item[key] for key in ('source','source_sha256','passed')} |
              {'expected_rules_sha256':digest(json.dumps(item['expected_rules']).encode()),
               'actual_rules_sha256':digest(json.dumps(item['actual_rules']).encode())} for item in measured]
    if any(item['passed'] is not True for item in result):
        raise RuntimeError('Loaded stylesheet does not match deployed source; refusing stale-resource capture: '+
                           ', '.join(item['source'] for item in result if not item['passed']))
    return result


def probe_native_input(page, evidence: dict, tap, frame: dict) -> dict:
    if (not isinstance(frame, dict) or not all(isinstance(frame.get(k), (int, float)) and math.isfinite(frame[k])
                                               for k in ('x','y','width','height')) or frame['width'] <= 0 or frame['height'] <= 0):
        raise ValueError('Native input validation requires a measured WebView frame')
    width, height = evidence['viewport']['width'], evidence['viewport']['height']
    controls = [node for node in evidence['nodes'] if node.get('clickable') and node.get('occlusion_observed')]
    result = {'status':'incomplete', 'scope':'Native delivery at visible interactive centers; business handlers intercepted during probe.',
              'controls':[], 'frame':frame}
    visual = evidence.get('visual_viewport',{})
    if visual.get('offset_left',0) or visual.get('offset_top',0) or abs(visual.get('scale',1)-1) > .01:
        result['reason'] = 'Native delivery currently requires an unzoomed visual viewport without offsets'
        return result
    if not 1 <= len(controls) <= 30:
        result['reason'] = 'Requires 1..30 visible interactive centers'
        return result
    page.evaluate(Path(__file__).with_name('native_input.js').read_text(encoding='utf-8'),
                  [node['selector'] for node in controls])
    try:
        for node in controls:
            rect = node['rect']
            x, y = rect['x'] + rect['width']/2, rect['y'] + rect['height']/2
            point = [round(frame['x'] + x*frame['width']/width), round(frame['y'] + y*frame['height']/height)]
            count = page.evaluate('() => window.__haprepairNativeProbe.events.length')
            tap(*point)
            try:
                page.wait_for_function('count => window.__haprepairNativeProbe.events.length > count', arg=count, timeout=1000)
            except Exception:
                pass  # Missing event is a failed measurement, never a retry of the tap.
            events = page.evaluate('count => window.__haprepairNativeProbe.events.slice(count)', count)
            passed = any(event['trusted'] and event['selector'] == node['selector']
                         and abs(event['x']-x) <= 3 and abs(event['y']-y) <= 3 for event in events)
            result['controls'].append({'node':node['key'], 'selector':node['selector'], 'point':point,
                                       'passed':passed, 'events':events})
        # ponytail: allow one second for released-control CSS transitions; persistent changes remain incomplete.
        result['state_settle_timeout_seconds'] = 1
        try:
            page.wait_for_function('() => window.__haprepairNativeProbe.fingerprint() === window.__haprepairNativeProbe.before',
                                   timeout=1000)
        except Exception:
            pass
        unchanged = page.evaluate('() => window.__haprepairNativeProbe.fingerprint() === window.__haprepairNativeProbe.before')
        result['state_unchanged'] = unchanged
        if not unchanged:
            result['state_changes'] = page.evaluate('''selectors => {
              const probe = window.__haprepairNativeProbe;
              const before = JSON.parse(probe.before), after = JSON.parse(probe.fingerprint());
              return before.flatMap((row,index) => JSON.stringify(row) === JSON.stringify(after[index]) ? [] : [{
                selector:selectors[index], connected_changed:row[0] !== after[index][0],
                text_changed:row[1] !== after[index][1], value_changed:row[2] !== after[index][2],
                before_rect:row.slice(3), after_rect:after[index].slice(3)
              }]);
            }''', [node['selector'] for node in controls])
        result['status'] = ('incomplete' if not unchanged else
                            'passed' if all(control['passed'] for control in result['controls']) else 'failed')
    finally:
        page.evaluate('''() => {
          const probe = window.__haprepairNativeProbe;
          if (!probe) return;
          for (const type of ['pointerdown','pointerup','click']) window.removeEventListener(type,probe.listener,true);
          delete window.__haprepairNativeProbe;
        }''')
    return result


@contextmanager
def forwarded_endpoint(platform: str, tool: str, target: str, remote_socket: str, output: Path):
    if platform not in ('android','harmony') or not re.fullmatch(r'[A-Za-z0-9_.:-]+',target):
        raise ValueError('Valid platform and explicit target required')
    if not re.fullmatch(r'webview_devtools_remote_[A-Za-z0-9_.-]+',remote_socket):
        raise ValueError('Provide the actual application WebView debug socket')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
    local, remote = f'tcp:{port}', 'localabstract:'+remote_socket
    base=[tool,'-s' if platform=='android' else '-t',target]
    create=['forward','--no-rebind',local,remote] if platform=='android' else ['fport',local,remote]
    remove=['forward','--remove',local] if platform=='android' else ['fport','rm',local,remote]
    output.mkdir(parents=True,exist_ok=True)
    raw=run_command(base+create,output,output/'forward-create.json',30)
    if re.search(rb'(?i)\b(error|failed|failure)\b|\[fail\]',raw):
        raise RuntimeError('Device forwarding failed')
    try:
        yield f'http://127.0.0.1:{port}'
    finally:
        run_command(base+remove,output,output/'forward-remove.json',30)
