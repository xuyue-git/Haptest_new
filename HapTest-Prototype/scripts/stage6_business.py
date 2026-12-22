"""Zero-model qualification of new upstream applications; old stage files stay frozen."""
from datetime import datetime, timezone
from pathlib import Path
import json
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from haprepair.analysis import analyze
from haprepair.evidence import write_json, timestamp
from haprepair.functional import FunctionTrace
from haprepair.pipeline import tree_hashes
from haprepair.repair import digest
from stage4_business import serve

RUNTIME = ROOT / 'out/stage6-runtime-20261011'
SPECS = [
    {'id': 'calculator-divide-zero', 'app': 'calculator-react', 'split': 'development'},
    {'id': 'stopwatch-reset-undefined', 'app': 'stopwatch', 'split': 'application-holdout'}]
FILES = {'calculator-react': ['src/logic/calculate.js', 'src/logic/operate.js', 'src/logic/isNumber.js'] +
         ['src/component/' + name + suffix for name in ('App', 'Button', 'ButtonPanel', 'Display') for suffix in ('.js', '.css')] + ['src/index.css'],
         'stopwatch': ['index.html', 'script.js', 'style.css', 'jquery.js']}
REQUIREMENTS = {
    'stopwatch-reset-undefined': 'After pointer Start, elapsed time, one pointer Lap and pointer Pause, Reset must stop timing, zero all four displayed fields, clear lap rows and the saved stopwatchState, and show Start without an uncaught error. Repeated reset with no PiP window must remain safe, and a subsequent pointer Start/Pause must work. Preserve pointer Lap, paused elapsed stability, P legacy start/pause and reload of a paused saved value. Known separate Space/L duplicate listeners, centisecond/minute/hour radix, real-time drift, PiP creation, audio/video/countdown and visual redesign are outside this case.',
    'calculator-divide-zero': '8 divided by 0 then equals must use the existing Divide by 0 error alert once, return the existing 0 fallback, and throw no uncaught error. AC then 2+3=5, 0.1+0.2=0.3, ordinary 8/2=4 and +/- sign controls must work. Preserve original React UI and Big.js decimal arithmetic.',
    'stopwatch-keyboard-once': 'One Space must start the stopwatch; another Space must pause it. One L must record exactly one lap while running. Preserve pointer start/pause/lap/reset, elapsed pause stability, and existing P/Enter/Numpad0 legacy shortcuts. No requirement to remove keyboard shortcuts or disable input globally.',
    'stopwatch-rollover': 'The displayed centisecond counter must carry after 100 ticks and the second counter after 60 seconds. In a paused Playwright clock, start then run 980ms must still show second 0 and centiseconds 98 or 99; 1000ms must show second 1; 59000ms must show minute 0 second 59; 60000ms minute 1 second 0. The original immediate initial tick may remain (0..1 centisecond at whole seconds). Preserve pointer pause/lap/reset, reload of a paused saved value and keyboard P start/pause. This bounded case does not require real-time drift, background, hour carry, media, countdown or visual redesign.'}


def assets():
    return {
        '/__stage6__/react.js': RUNTIME / 'vendor/react/umd/react.production.min.js',
        '/__stage6__/react-dom.js': RUNTIME / 'vendor/react-dom/umd/react-dom.production.min.js',
        '/__stage6__/prop-types.js': RUNTIME / 'vendor/prop-types/prop-types.min.js',
        '/__stage6__/big.js': RUNTIME / 'vendor/big.js/big.js',
        '/__stage6__/babel.js': RUNTIME / 'vendor/babel-standalone/babel.min.js',
        '/__stage6__/big-module.js': RUNTIME / 'big-module.js',
        '/__stage6__/calculator.js': RUNTIME / 'calculator.js'}


def calculator_html(source):
    html = (source / 'public/index.html').read_text(encoding='utf-8').replace('%PUBLIC_URL%', '/public')
    styles = ['src/index.css'] + ['src/component/' + name + '.css' for name in ('App', 'Button', 'ButtonPanel', 'Display')]
    html = html.replace('</head>', ''.join('<link rel="stylesheet" href="/' + name + '">' for name in styles) +
        '<script type="importmap">{"imports":{"big.js":"/__stage6__/big-module.js"}}</script></head>')
    scripts = ''.join('<script src="/__stage6__/' + name + '.js"></script>' for name in ('react', 'react-dom', 'prop-types', 'big', 'babel', 'calculator'))
    return html.replace('</body>', scripts + '</body>')


def calc_buttons(page, names):
    for name in names:
        page.get_by_role('button', name=name, exact=True).click()
    return page.locator('.component-display').inner_text()


def calc_controls(page):
    return {
        'addition': calc_buttons(page, ['AC', '2', '+', '3', '=']) == '5',
        'decimal': calc_buttons(page, ['AC', '0', '.', '1', '+', '0', '.', '2', '=']) == '0.3',
        'division': calc_buttons(page, ['AC', '8', '÷', '2', '=']) == '4',
        'sign': calc_buttons(page, ['AC', '2', '+/-']) == '-2'}


def watch_state(page):
    return page.evaluate("""() => ({digits:['hr','min','sec','count'].map(id=>Number(document.getElementById(id).textContent)),
        running:timer, laps:document.querySelectorAll('#record-table-body tr').length,
        button:document.getElementById('start').textContent.trim(), stored:localStorage.getItem('stopwatchState')})""")


def watch_controls(page):
    page.locator('#reset').click(force=True)
    page.locator('#start').click(force=True); page.clock.run_for(200)
    running = watch_state(page)
    page.locator('#lap').click(force=True); recorded = watch_state(page)
    page.locator('#start').click(force=True); paused = watch_state(page)
    page.clock.run_for(200); stable = watch_state(page)
    page.locator('#reset').click(force=True); reset = watch_state(page)
    page.keyboard.press('p'); p_started = watch_state(page)
    page.keyboard.press('p'); p_paused = watch_state(page)
    page.locator('#reset').click(force=True)
    return {'pointer_start': running['running'], 'pointer_lap': recorded['laps'] == 1,
        'pointer_pause': not paused['running'] and paused['digits'] == stable['digits'],
        'pointer_reset': not reset['running'] and reset['digits'] == [0, 0, 0, 0] and reset['laps'] == 0,
        'legacy_p': p_started['running'] and not p_paused['running']}


def watch_reset_probe(page, reload_traced):
    page.locator('#start').click(force=True); page.clock.run_for(200)
    running = watch_state(page)
    page.locator('#lap').click(force=True); recorded = watch_state(page)
    page.locator('#start').click(force=True); paused = watch_state(page)
    page.clock.run_for(200); stable = watch_state(page)
    page.keyboard.press('p'); p_started = watch_state(page)
    page.keyboard.press('p'); p_paused = watch_state(page)
    reload_traced(); reloaded = watch_state(page)
    controls = {'pointer_start': running['running'], 'pointer_lap': recorded['laps'] == 1,
        'pointer_pause': not paused['running'] and paused['digits'] == stable['digits'],
        'legacy_p': p_started['running'] and not p_paused['running'],
        'paused_reload': reloaded['digits'] == p_paused['digits'] and not reloaded['running']}
    page.locator('#start').click(force=True); page.clock.run_for(200)
    page.locator('#lap').click(force=True); page.locator('#start').click(force=True)
    before = watch_state(page)
    page.locator('#reset').click(force=True); after = watch_state(page)
    page.locator('#reset').click(force=True); repeated = watch_state(page)
    page.locator('#start').click(force=True); restarted = watch_state(page)
    page.locator('#start').click(force=True); repaused = watch_state(page)
    return {'before': before, 'after': after, 'repeated': repeated, 'controls': controls,
            'restart_ok': restarted['running'] and not repaused['running'],
            'reset_ok': before['laps'] == 1 and any(before['digits']) and before['stored'] is not None
                and after['digits'] == [0, 0, 0, 0] and not after['running'] and after['laps'] == 0
                and after['stored'] is None and after['button'] == 'Start'
                and repeated['digits'] == [0, 0, 0, 0] and repeated['stored'] is None}


def run_case(browser, spec, source, output):
    assert not output.exists(), 'Use a fresh qualification directory.'
    output.mkdir(parents=True)
    before = tree_hashes(source)
    packet = {'started_at': timestamp(), 'case': spec['id'], 'author': 'qualification',
              'generation_requests': 0, 'errors': [], 'blocked_requests': [], 'source_before': before}
    report = {'scenario': spec['id'], 'requirements': REQUIREMENTS[spec['id']], 'targets': {}}
    context = browser.new_context(viewport={'width': 376, 'height': 743}, locale='en-US', timezone_id='UTC')
    page = context.new_page(); page.set_default_timeout(15000)
    page.on('pageerror', lambda error: packet['errors'].append(str(error)))
    trace = FunctionTrace(page)
    if spec['app'] == 'stopwatch':
        page.clock.install(time=datetime(2026, 1, 15, 0, 0, tzinfo=timezone.utc))
    loaded = {}
    def response_bytes(response):
        path = urlsplit(response.url).path.lstrip('/')
        if path in FILES[spec['app']] or path + '.js' in FILES[spec['app']]:
            try: loaded[path if path in FILES[spec['app']] else path + '.js'] = digest(response.body())
            except Exception as error: packet.setdefault('response_body_errors', []).append({'path': path, 'error': repr(error)})
    page.on('response', response_bytes)
    resources = {'/script.js': 'script.js', '/index.html': 'index.html', '/jquery.js': 'jquery.js'} if spec['app'] == 'stopwatch' else {
        '/src/logic/calculate.js': 'src/logic/calculate.js', '/src/logic/operate': 'src/logic/operate.js', '/src/logic/isNumber': 'src/logic/isNumber.js'}
    def reload_traced():
        nonlocal trace
        # A reload invalidates old CDP script IDs: persist that coverage first.
        write_json(output / 'pre-reload-coverage.json', trace.finish(source, resources))
        page.reload()
        trace = FunctionTrace(page)
    try:
        with serve(source) as base:
            pinned = assets()
            cdn = {
                'https://cdnjs.cloudflare.com/ajax/libs/jquery/3.4.0/jquery.min.js': RUNTIME / 'stopwatch-vendor/jquery-3.4.0/dist/jquery.min.js',
                'https://cdn.jsdelivr.net/npm/bootstrap@5.2.2/dist/js/bootstrap.bundle.min.js': RUNTIME / 'stopwatch-vendor/bootstrap-5.2.2/dist/js/bootstrap.bundle.min.js',
                'https://maxcdn.bootstrapcdn.com/bootstrap/4.0.0/css/bootstrap.min.css': RUNTIME / 'stopwatch-vendor/bootstrap-4.0.0/dist/css/bootstrap.min.css'}
            def route(request):
                url = request.request.url; parts = urlsplit(url)
                if url in cdn:
                    file = cdn[url]; request.fulfill(body=file.read_bytes(), content_type='text/css' if file.suffix == '.css' else 'application/javascript')
                elif parts.hostname != '127.0.0.1':
                    packet['blocked_requests'].append(url); request.abort()
                elif parts.path in pinned:
                    request.fulfill(body=pinned[parts.path].read_bytes(), content_type='application/javascript')
                elif parts.path == '/__stage6__/calculator.html':
                    request.fulfill(body=calculator_html(source), content_type='text/html')
                elif parts.path in ('/src/logic/operate', '/src/logic/isNumber'):
                    request.fulfill(body=(source / (parts.path.lstrip('/') + '.js')).read_bytes(), content_type='application/javascript')
                else: request.continue_()
            page.route('**/*', route)
            page.goto(base + ('/__stage6__/calculator.html' if spec['app'] == 'calculator-react' else '/index.html'))
            if spec['app'] == 'calculator-react':
                page.get_by_role('button', name='AC', exact=True).wait_for()
                controls = calc_controls(page); messages = []
                page.on('dialog', lambda dialog: (messages.append(dialog.message), dialog.accept()))
                value = calc_buttons(page, ['AC', '8', '÷', '0', '='])
                data = {'display': value, 'alerts': messages[:], 'uncaught_errors': packet['errors'][:], 'controls': controls}
                data['passed'] = value == '0' and messages == ['Divide by 0 error'] and not packet['errors'] and all(controls.values())
            else:
                page.clock.pause_at(datetime(2026, 1, 15, 0, 1, tzinfo=timezone.utc))
                if spec['id'] == 'stopwatch-reset-undefined':
                    data = watch_reset_probe(page, reload_traced)
                    data['passed'] = data['reset_ok'] and data['restart_ok'] and all(data['controls'].values()) and not packet['errors']
                elif spec['id'] == 'stopwatch-keyboard-once':
                    controls = watch_controls(page)
                    page.keyboard.press('Space'); started = watch_state(page)
                    page.clock.run_for(200)
                    page.keyboard.press('Space'); paused = watch_state(page)
                    page.locator('#reset').click(force=True); page.locator('#start').click(force=True)
                    page.clock.run_for(200); page.keyboard.press('l'); lap = watch_state(page)
                    data = {'space_started': started['running'], 'space_paused': not paused['running'],
                            'one_lap': lap['laps'] == 1, 'actual_laps': lap['laps'], 'controls': controls}
                    data['passed'] = all(data[name] for name in ('space_started', 'space_paused', 'one_lap')) and all(controls.values()) and not packet['errors']
                else:
                    controls = watch_controls(page)
                    page.locator('#reset').click(force=True); page.locator('#start').click(force=True)
                    checkpoints = []
                    for elapsed, delta in ((980, 980), (1000, 20), (59000, 58000), (60000, 1000)):
                        page.clock.run_for(delta); state = watch_state(page)
                        checkpoints.append({'elapsed_ms': elapsed, **state})
                    a, b, c, d = [row['digits'] for row in checkpoints]
                    data = {'checkpoints': checkpoints, 'controls': controls}
                    data['passed'] = (a[:3] == [0, 0, 0] and 98 <= a[3] <= 99 and b[:3] == [0, 0, 1]
                        and c[:3] == [0, 0, 59] and d[:3] == [0, 1, 0] and all(0 <= row[3] <= 1 for row in (b, c, d))
                        and all(controls.values()) and not packet['errors'])
            page.evaluate('() => document.fonts.ready')
            page.screenshot(path=str(output / 'screenshot.png'))
            evidence = page.evaluate((ROOT / 'haprepair/probe.js').read_text(encoding='utf-8'), {'sourceDocument': 'public/index.html' if spec['app'] == 'calculator-react' else 'index.html'})
            evidence.update(schema=1, scenario=spec['id'], producer='playwright-chromium')
            analysis = analyze(evidence, source); analysis['issues'] = []
            packet.update(actual=data, passed=data['passed'], loaded_hashes=loaded,
                loaded_source_matches=all(loaded.get(name) == digest((source / name).read_bytes()) for name in FILES[spec['app']]), browser=browser.version)
            coverage = trace.finish(source, resources)
            check = {'id': spec['id'], 'action': 'assert_business', 'requirement': REQUIREMENTS[spec['id']],
                     'expected': REQUIREMENTS[spec['id']], 'actual': data, 'passed': data['passed'], 'runtime_trace': coverage['candidates']}
            report['targets']['UTC-376'] = {'analysis': analysis, 'checks': [check]}
            packet.update(actual=data, passed=data['passed'], loaded_hashes=loaded,
                          loaded_source_matches=all(loaded.get(name) == digest((source / name).read_bytes()) for name in FILES[spec['app']]),
                          browser=browser.version, candidates=len(coverage['candidates']))
            write_json(output / 'evidence.json', evidence); write_json(output / 'coverage.json', coverage)
    except Exception as error:
        packet.update(passed=False, harness_error=repr(error)); raise
    finally:
        packet.update(completed_at=timestamp(), source_unchanged=before == tree_hashes(source))
        write_json(output / 'qualification.json', packet); write_json(output / 'report.json', report)
        context.close()
    return report, packet


if __name__ == '__main__':
    from playwright.sync_api import sync_playwright
    base = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else ROOT / 'out/stage6-qualified-baseline-v3-20261011'
    assert base.resolve().is_relative_to((ROOT / 'out').resolve()) and not base.exists()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        try:
            for spec in SPECS:
                source = ROOT / ('out/stage6-sources-20261011/screening/calculator-react/source' if spec['app'] == 'calculator-react' else 'out/stage6-stopwatch-retry-20261011/source')
                report, packet = run_case(browser, spec, source, base / spec['id'])
                print(json.dumps({'case': spec['id'], 'passed': packet['passed'], 'source_bytes': packet['loaded_source_matches'], 'errors': packet['errors'], 'controls': packet['actual']['controls'], 'candidates': packet['candidates']}), flush=True)
        finally: browser.close()
