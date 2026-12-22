"""Real flatnotes UI + API + disk checks, with visible browser and saved traces."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haprepair.consistency import summarize, write_report
from haprepair.evidence import timestamp, write_json
from haprepair.pipeline import tree_hashes
from haprepair.repair import digest

PROFILES = {'phone': (390, 844), 'tablet': (820, 1180), 'desktop': (1366, 768)}
TITLE = 'HapTest 研究记录'
BODY = '## 研究记录\n\nhaptestalpha 中文 😀\n\n第二段。'
UPDATED = '## 修改记录\n\nhaptestbeta 中文 😀\n\n已保存的第二段。'
RESIZED = UPDATED + '\n\n窗口变化后仍应保留。'
RECOVERED = RESIZED + '\n\n失败后重新保存。'
TASKS = ('T01-create', 'T02-edit-reload', 'T03-search', 'T04-discard',
         'T05-resize', 'T06-inputs', 'T07-handoff', 'T08-failed-save')
IGNORED = frozenset({'node_modules', 'dist', '__pycache__', '.venv', '.flatnotes', '.git'})


def normalized(value: str | None) -> str:
    return (value or '').replace('\r\n', '\n').rstrip('\n')


def verify_ui(observed: dict, title: str, content: str) -> bool:
    # Fixtures deliberately contain only headings and plain paragraphs; not a Markdown parser.
    plain = re.sub(r'(?m)^#{1,6} +', '', content)
    expected_text = content if observed.get('mode') == 'editor' else plain
    correct = observed.get('title') == title and ' '.join(observed.get('text', '').split()) == ' '.join(expected_text.split())
    if observed.get('mode') == 'view':
        headings = [{'level': len(mark), 'text': text} for mark, text in re.findall(r'(?m)^(#{1,6}) +(.+)$', content)]
        correct = correct and observed.get('headings') == headings
    return correct


def verify_test_files(root: Path, expected: dict) -> bool:
    root = root.resolve()
    for name, value in expected.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file() or digest(path.read_bytes()) != value:
            return False
    return bool(expected)


def verify_note(data_root: Path, title: str, api_note: dict, expected: str) -> dict:
    root = data_root.resolve()
    file = (root / (title + '.md')).resolve()
    if file.parent != root:
        raise ValueError('Note observation must remain inside this run data')
    disk = file.read_text(encoding='utf-8') if file.is_file() else None
    matches = (file.is_file() and api_note.get('title') == title
               and normalized(api_note.get('content')) == normalized(expected)
               and normalized(disk) == normalized(expected))
    return {'matches': matches, 'api': api_note, 'disk': disk, 'file': file.name,
            'expected_content': expected, 'file_exists': file.is_file()}


def request(base: str, path: str, method: str = 'GET', payload: dict | None = None) -> tuple[int, object]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    req = Request(base + path, data=body, method=method, headers={'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=8) as response:
            return response.status, json.loads(response.read().decode('utf-8'))
    except HTTPError as error:
        return error.code, json.loads(error.read().decode('utf-8'))


@contextmanager
def server(setup: dict, source: Path, folder: Path, *, port: int = 0, keep: bool = False):
    folder.mkdir(parents=True, exist_ok=False)
    data = folder / 'data'
    data.mkdir()
    if not port:
        with socket.socket() as selection:
            selection.bind(('127.0.0.1', 0))
            port = selection.getsockname()[1]
    env = dict(os.environ, FLATNOTES_PATH=str(data), FLATNOTES_AUTH_TYPE='none',
               PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
    argv = [setup['python'], '-m', 'uvicorn', 'main:app', '--app-dir', str(source / 'server'),
            '--host', '127.0.0.1', '--port', str(port)]
    base = 'http://127.0.0.1:' + str(port)
    with (folder / 'server.log').open('wb') as log:
        process = subprocess.Popen(argv, cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    identity = {'pid': process.pid, 'argv': argv, 'source': str(source), 'data': str(data),
                'url': base, 'started_at': timestamp(), 'keep_requested': keep}
    write_json(folder / 'server.json', identity)
    ready = False
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('Owned application server exited; inspect server.log')
            try:
                status, value = request(base, '/health')
                if status == 200 and value == 'OK':
                    ready = True
                    break
            except (OSError, ValueError):
                pass
            time.sleep(.2)
        if not ready:
            raise TimeoutError('Actual flatnotes /health did not become ready')
        identity.update(health_ready=True, ready_at=timestamp())
        write_json(folder / 'server.json', identity)
        yield base, data
    finally:
        if not (keep and ready):
            # Popen is the exact process this invocation created; no PID discovery or global kill.
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            identity.update(stopped_at=timestamp(), exit_code=process.poll())
        else:
            identity['kept_running'] = True
        write_json(folder / 'server.json', identity)


class BusinessSuite:
    def __init__(self, page, browser, base: str, data: Path, output: Path, profile: str):
        self.page, self.browser, self.base, self.data = page, browser, base, data
        self.output, self.profile = output, profile
        self.errors: list[str] = []
        self.console: list[dict] = []
        self.responses: list[dict] = []
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        page.on('console', lambda item: self.console.append({'type': item.type, 'text': item.text}))
        page.on('dialog', lambda dialog: dialog.accept() if dialog.type == 'beforeunload' else dialog.dismiss())
        page.on('response', self.response)

    def response(self, response):
        if '/api/' in response.url:
            self.responses.append({'url': response.url, 'method': response.request.method, 'status': response.status})

    def editor(self, page=None):
        return (page or self.page).locator('.toastui-editor-md-container [contenteditable="true"]').filter(visible=True)

    def edit(self, content: str, page=None):
        editor = self.editor(page)
        editor.wait_for(state='visible')
        editor.fill(content)

    def open_note(self):
        self.page.goto(self.base + '/note/' + quote(TITLE))
        self.page.get_by_role('button', name='Edit', exact=True).wait_for()

    def begin_edit(self):
        if not self.page.get_by_placeholder('Title', exact=True).is_visible():
            self.page.get_by_role('button', name='Edit', exact=True).click()
        self.editor().wait_for(state='visible')

    def save(self, page=None, *, touch=False, keyboard=False):
        page = page or self.page
        with page.expect_response(lambda r: '/api/notes' in r.url and r.request.method in ('POST', 'PATCH')) as pending:
            if keyboard:
                self.editor(page).press('Control+Enter')
            elif touch:
                page.get_by_role('button', name='Save', exact=True).tap()
            else:
                page.get_by_role('button', name='Save', exact=True).click()
        response = pending.value
        if response.status != 200:
            raise RuntimeError('UI save response was HTTP ' + str(response.status))
        page.get_by_text('Note saved successfully ✓', exact=True).last.wait_for()

    def observed(self, title: str, expected: str) -> dict:
        status, api_note = request(self.base, '/api/notes/' + quote(title))
        proof = verify_note(self.data, title, api_note if isinstance(api_note, dict) else {}, expected)
        proof['http_status'] = status
        proof['matches'] = proof['matches'] and status == 200
        return proof

    def ui(self, title: str, expected: str, page=None) -> dict:
        page = page or self.page
        if page.get_by_placeholder('Title', exact=True).is_visible():
            actual = {'title': page.get_by_placeholder('Title', exact=True).input_value(),
                      'text': self.editor(page).inner_text(), 'mode': 'editor'}
        else:
            label = page.locator('span[title]').filter(has_text=title).filter(visible=True)
            viewer = page.locator('.toast-viewer')
            actual = {'title': label.inner_text(), 'text': viewer.inner_text(), 'mode': 'view',
                      'headings': viewer.locator('h1,h2,h3,h4,h5,h6').evaluate_all(
                          '(nodes) => nodes.map(n => ({level:Number(n.tagName.slice(1)),text:n.textContent}))')}
        return {'actual': actual, 'matches': verify_ui(actual, title, expected)}

    def proof(self, title: str, expected: str, page=None) -> dict:
        proof = self.observed(title, expected)
        proof['ui'] = self.ui(title, expected, page)
        proof['matches'] = proof['matches'] and proof['ui']['matches']
        return proof

    @staticmethod
    def semantic(proof: dict) -> dict:
        return {'title': proof['api'].get('title'), 'content': proof['api'].get('content'),
                'ui': proof['ui']['actual']}

    def create(self):
        self.page.goto(self.base + '/new')
        self.page.get_by_placeholder('Title', exact=True).fill(TITLE)
        self.edit(BODY)
        self.save()
        proof = self.proof(TITLE, BODY)
        return proof, self.semantic(proof)

    def edit_reload(self):
        self.open_note()
        self.begin_edit()
        self.edit(UPDATED)
        self.save()
        self.page.reload()
        self.page.locator('.toast-viewer').wait_for()
        proof = self.proof(TITLE, UPDATED)
        return proof, self.semantic(proof)

    def search(self):
        self.page.goto(self.base)
        field = self.page.get_by_placeholder('Search...', exact=True)
        field.fill('haptestbeta')
        field.press('Enter')
        # Search links also contain timestamps and highlighted excerpts in their accessible names.
        result_link = self.page.get_by_role('link').filter(has_text=TITLE)
        result_link.wait_for()
        result_link.click()
        self.page.locator('.toast-viewer').wait_for()
        status, notes = request(self.base, '/api/search?term=haptestbeta')
        titles = sorted(note['title'] for note in notes) if status == 200 else []
        proof = self.proof(TITLE, UPDATED)
        proof.update(search_titles=titles, matches=proof['matches'] and TITLE in titles)
        return proof, {'search_titles': titles, **self.semantic(proof)}

    def discard(self):
        self.open_note()
        self.begin_edit()
        self.edit('## 放弃修改\n\n这段内容不应保存。')
        self.page.get_by_role('button', name='Edit', exact=True).click()
        self.page.get_by_role('button', name='Discard', exact=True).click()
        self.page.locator('.toast-viewer').wait_for()
        proof = self.proof(TITLE, UPDATED)
        return proof, self.semantic(proof)

    def resize(self):
        self.open_note()
        self.begin_edit()
        self.edit(RESIZED)
        before = self.editor().inner_text()
        width, height = PROFILES[self.profile]
        self.page.set_viewport_size({'width': height if width < 1000 else 1024, 'height': width if width < 1000 else height})
        after = self.editor().inner_text()
        self.save()
        proof = self.proof(TITLE, RESIZED)
        proof.update(editor_before=before, editor_after=after, matches=proof['matches'] and before == after)
        self.page.set_viewport_size({'width': width, 'height': height})
        return proof, {'preserved_on_resize': before == after, **self.semantic(proof)}

    def inputs(self):
        self.page.goto(self.base + '/new')
        self.page.get_by_placeholder('Title', exact=True).fill('HapTest Keyboard')
        self.edit('keyboard input checkpoint')
        self.save(keyboard=True)
        keyboard = self.proof('HapTest Keyboard', 'keyboard input checkpoint')
        width, height = PROFILES[self.profile]
        context = self.browser.new_context(viewport={'width': width, 'height': height}, has_touch=True,
                                           locale='zh-CN', timezone_id='Asia/Kuala_Lumpur')
        context.tracing.start(screenshots=True, snapshots=True, sources=True)
        errors = []
        try:
            touch = context.new_page()
            touch.on('pageerror', lambda error: errors.append(str(error)))
            touch.goto(self.base + '/new')
            touch.get_by_placeholder('Title', exact=True).fill('HapTest Touch')
            self.edit('touch input checkpoint', touch)
            self.save(touch, touch=True)
            touch_proof = self.proof('HapTest Touch', 'touch input checkpoint', touch)
            touch.wait_for_timeout(1250)
            self.page.bring_to_front()
            proof = {'matches': keyboard['matches'] and touch_proof['matches'] and not errors, 'keyboard': keyboard,
                     'touch': touch_proof, 'application_errors': errors,
                     'touch_trace': 'T06-touch-trace.zip',
                     'touch_scope': 'separate browser touch context, not physical device'}
            proof['coverage'] = 'Documented Ctrl+Enter save and touch Save tap; text entry uses browser automation, not real IME.'
            return proof, {'keyboard': self.semantic(keyboard), 'touch': self.semantic(touch_proof)}
        finally:
            context.tracing.stop(path=str(self.output / 'T06-touch-trace.zip'))
            context.close()

    def handoff(self):
        contexts, pages, errors, reads = [], [], [], []
        transferred = '## 多端接力\n\nhandoffentry 中文 😀'
        try:
            for target in (name for name in PROFILES if name != self.profile):
                width, height = PROFILES[target]
                context = self.browser.new_context(viewport={'width': width, 'height': height},
                                                  locale='zh-CN', timezone_id='Asia/Kuala_Lumpur')
                context.tracing.start(screenshots=True, snapshots=True, sources=True)
                contexts.append((target, context))
                other = context.new_page()
                other.on('pageerror', lambda error: errors.append(str(error)))
                other.goto(self.base + '/note/' + quote(TITLE))
                other.reload()
                other.locator('.toast-viewer').wait_for()
                reads.append(self.proof(TITLE, RESIZED, other))
                pages.append(other)
            editor, remover = pages
            editor.get_by_role('button', name='Edit', exact=True).click()
            self.edit(transferred, editor)
            self.save(editor)
            edited = self.proof(TITLE, transferred, editor)
            remover.reload()
            remover.locator('.toast-viewer').wait_for()
            refreshed = self.proof(TITLE, transferred, remover)
            remover.get_by_role('button', name='Delete', exact=True).click()
            modal = remover.locator('div.fixed.z-50').filter(has_text='Confirm Deletion')
            modal.get_by_role('button', name='Cancel', exact=True).click()
            cancelled = self.observed(TITLE, transferred)
            remover.get_by_role('button', name='Delete', exact=True).click()
            modal.get_by_role('button', name='Delete', exact=True).click()
            remover.wait_for_url(self.base + '/')
            status, deleted_response = request(self.base, '/api/notes/' + quote(TITLE))
            deletion = status == 404 and not (self.data / (TITLE + '.md')).exists()
            deleted_views = []
            for participant in (editor, self.page):
                participant.goto(self.base + '/note/' + quote(TITLE))
                participant.get_by_text('Note not found', exact=True).wait_for()
                deleted_views.append(participant.get_by_text('Note not found', exact=True).inner_text())
            # Restore through the real UI for the following independent failure/retry case.
            self.page.goto(self.base + '/new')
            self.page.get_by_placeholder('Title', exact=True).fill(TITLE)
            self.edit(RESIZED)
            self.save()
            restored = self.proof(TITLE, RESIZED)
            self.page.wait_for_timeout(1250)
            proof = {'matches': all(item['matches'] for item in reads + [edited, refreshed, cancelled, restored]) and deletion and not errors,
                     'other_profiles_initial_reads': reads, 'edit': edited, 'refreshed_read': refreshed,
                     'cancel_delete': cancelled, 'delete_status': status, 'delete_response': deleted_response,
                     'delete_views': deleted_views, 'restored': restored, 'application_errors': errors}
            return proof, {'initial_ui': [item['ui']['actual'] for item in reads],
                           'updated_ui': refreshed['ui']['actual'], 'delete_views': deleted_views,
                           'delete_status': status, 'restored': self.semantic(restored)}
        finally:
            for target, context in contexts:
                context.tracing.stop(path=str(self.output / ('T07-handoff-' + target + '-trace.zip')))
                context.close()
            self.page.bring_to_front()

    def failed_save(self):
        self.open_note()
        self.begin_edit()
        self.edit(RECOVERED)
        blocked = []
        pattern = '**/api/notes/**'
        def abort_save(route):
            if route.request.method == 'PATCH':
                blocked.append({'url': route.request.url, 'method': 'PATCH'})
                route.abort('failed')
            else:
                route.continue_()
        self.page.route(pattern, abort_save)
        try:
            self.page.get_by_role('button', name='Save', exact=True).click()
            self.page.get_by_text('Unknown error communicating with the server. Please try again.', exact=True).wait_for()
            before_retry = self.observed(TITLE, RESIZED)
            false_success = self.page.get_by_text('Note saved successfully ✓', exact=True).is_visible()
        finally:
            self.page.unroute(pattern, abort_save)
        self.save()
        after_retry = self.proof(TITLE, RECOVERED)
        proof = {'matches': len(blocked) == 1 and before_retry['matches'] and after_retry['matches'] and not false_success,
                 'controlled_condition': 'one actual PATCH deliberately aborted; source and response body unchanged',
                 'blocked': blocked, 'before_retry': before_retry, 'after_retry': after_retry, 'false_success': false_success}
        return proof, {'failed_save_preserved_data': before_retry['matches'], 'retry': self.semantic(after_retry)}

    def run(self) -> list[dict]:
        checks = []
        operations = (self.create, self.edit_reload, self.search, self.discard,
                      self.resize, self.inputs, self.handoff, self.failed_save)
        for task, operation in zip(TASKS, operations):
            start = len(self.errors)
            check = {'id': task, 'started_at': timestamp(), 'expected': 'Declared UI task and independent API/file contract pass with no uncaught application error.'}
            try:
                actual, semantic = operation()
                # Explicit bounded error-observation window for the app's documented 1000ms content debounce.
                # It is not used as evidence that an asynchronous save succeeded.
                self.page.wait_for_timeout(1250)
                check.update(actual=actual, semantic=semantic,
                             passed=bool(actual['matches']) and not self.errors[start:],
                             application_errors=self.errors[start:])
            except Exception as error:
                check.update(status='error', passed=None, error=f'{type(error).__name__}: {error}',
                             application_errors=self.errors[start:])
            check['completed_at'] = timestamp()
            try:
                self.page.screenshot(path=str(self.output / (task + '.png')))
                check['screenshot'] = task + '.png'
            except Exception as error:
                check['capture_error'] = repr(error)
            checks.append(check)
            write_json(self.output / 'checks.json', checks)
            print(json.dumps({'profile': self.profile, 'check': task, 'passed': check['passed'],
                              'status': check.get('status'), 'errors': check.get('application_errors')}, ensure_ascii=False), flush=True)
        write_json(self.output / 'browser-observations.json', {'page_errors': self.errors, 'console': self.console,
                                                              'api_responses': self.responses})
        return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--setup', type=Path, default=ROOT / 'out/testing-first-setup-20261018/setup.json')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--headed', action='store_true')
    parser.add_argument('--slow-mo', type=int, default=100)
    parser.add_argument('--profiles', nargs='+', choices=tuple(PROFILES), default=list(PROFILES))
    parser.add_argument('--keep-server', action='store_true')
    args = parser.parse_args()
    output = args.out.resolve()
    if not output.is_relative_to(ROOT / 'out') or output.exists():
        raise ValueError('A fresh directory inside project out is required')
    setup = json.loads(args.setup.read_text(encoding='utf-8'))
    source = (args.source or Path(setup['source_root'])).resolve()
    before = tree_hashes(source, IGNORED)
    output.mkdir(parents=True)
    test_files = [Path(__file__), ROOT / 'haprepair/consistency.py']
    frozen = {str(path.relative_to(ROOT)): digest(path.read_bytes()) for path in test_files}
    write_json(output / 'test-freeze.json', frozen)
    snapshot = output / 'implementation'
    snapshot.mkdir()
    for path in test_files:
        (snapshot / path.name).write_bytes(path.read_bytes())
    from playwright.sync_api import sync_playwright
    runs = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=not args.headed, slow_mo=args.slow_mo)
        try:
            for index, profile in enumerate(args.profiles):
                folder = output / profile
                folder.mkdir()
                run = {'profile': profile, 'checks': [], 'trace': profile + '/trace.zip',
                       'environment': {'kind': 'browser-viewport-emulation', 'viewport': PROFILES[profile],
                                       'browser': browser.version, 'locale': 'zh-CN', 'timezone': 'Asia/Kuala_Lumpur',
                                       'dpr': 1, 'touch_in_primary_context': False}}
                try:
                    with server(setup, source, folder / 'server', keep=args.keep_server and index == len(args.profiles) - 1) as (base, data):
                        run['url'] = base
                        width, height = PROFILES[profile]
                        context = browser.new_context(viewport={'width': width, 'height': height}, device_scale_factor=1,
                                                      locale='zh-CN', timezone_id='Asia/Kuala_Lumpur')
                        context.tracing.start(screenshots=True, snapshots=True, sources=True)
                        try:
                            page = context.new_page()
                            page.set_default_timeout(12000)
                            suite = BusinessSuite(page, browser, base, data, folder, profile)
                            run['checks'] = suite.run()
                            run['screenshots'] = [profile + '/' + item['screenshot'] for item in run['checks'] if item.get('screenshot')]
                        finally:
                            context.tracing.stop(path=str(folder / 'trace.zip'))
                            context.close()
                except Exception as error:
                    run['error'] = f'{type(error).__name__}: {error}'
                write_json(folder / 'run.json', run)
                runs.append(run)
                write_report(output, summarize(runs, tuple(args.profiles), TASKS))
        finally:
            browser.close()
    result = summarize(runs, tuple(args.profiles), TASKS)
    identity = {key: setup.get(key) for key in ('source_commit', 'source_tag', 'source_archive_sha256',
                'source_manifest', 'runtime_version', 'runtime_archive_sha256', 'node_version', 'npm_version',
                'frontend_build', 'dependency_logs', 'upstream_python_package_version', 'upstream_frontend_version')}
    result.update(started_source_hashes=before, source_unchanged=before == tree_hashes(source, IGNORED),
                  source=str(source), provenance=identity, model_repairs=0,
                  completed_at=timestamp(), test_hashes=frozen, tests_unchanged=verify_test_files(ROOT, frozen),
                  frontend_assets=tree_hashes(source / 'client/dist'))
    if not result['source_unchanged'] or not result['tests_unchanged']:
        result['verdict'] = 'incomplete'
        result['integrity_error'] = 'Application source or frozen test implementation changed during observation'
    write_report(output, result)
    print(json.dumps({'report': str(output / 'report.html'), 'verdict': result['verdict'], 'counts': result['counts']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
