"""Real ArkUI business checks; no browser surrogate or model service requests."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import traceback
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from haprepair.evidence import timestamp, write_json
from haprepair.devices import native_action, select_node
from haprepair.pipeline import IGNORED_SOURCE_NAMES, tree_hashes
from stage6_native_qualify import NativeDevice

BUNDLE = 'cn.lancenas.joplinhap'
TARGET = '127.0.0.1:15557'
DATABASE_DIR = '/data/app/el2/100/database/' + BUNDLE + '/entry/rdb'
IGNORED = IGNORED_SOURCE_NAMES
TASK_IDS = ('N01-create-save-reopen', 'N02-edit-restart', 'N03-explicit-search',
            'N04-search-return-freshness', 'N05-delete-cancel', 'N06-delete-confirm',
            'N07-trash-create-ownership', 'N08-healthy-survival')
FIXTURES = {
    'A': {'title': 'HapTestAlpha', 'body': 'AlphaFirstLine\nAlphaSecondLine'},
    'A_edit': {'title': 'HapTestAlphaEdited', 'body': 'AlphaUpdatedFirst\nAlphaUpdatedSecond'},
    'B': {'title': 'HapTestBravo', 'body': 'NeedleHapTestDelta\nBravoSecondLine'},
    'B_edit': {'title': 'HapTestCharlie', 'body': 'CharlieFirstLine\nCharlieSecondLine'},
    'H': {'title': 'HapTestHealthy', 'body': 'HealthyFirstLine\nHealthySecondLine'},
    'T': {'title': 'HapTestFromTrash', 'body': 'TrashFirstLine\nTrashSecondLine'},
}


def business_check(identifier: str, expected: dict, actual: dict | None, *, error: str | None = None) -> dict:
    if not expected and error is None:
        error = 'Nonempty independent expectations are required'
    if not actual and error is None:
        error = 'A nonempty actual observation is required'
    observed = actual is not None and error is None
    passed = all(actual.get(key) == value for key, value in expected.items()) if observed else None
    return {'id': identifier, 'expected': expected, 'actual': actual, 'passed': passed,
            'status': ('passed' if passed else 'failed') if observed else 'error', 'error': error}


def read_database(path: Path) -> dict:
    """Analyze a full copy: SQLite's read-only WAL reader may still modify SHM."""
    try:
        if not path.is_file():
            raise ValueError('Collected database is missing')
        with tempfile.TemporaryDirectory(prefix='HapTestSQLiteAnalysis-') as temporary:
            copied = Path(temporary) / 'rdb'
            shutil.copytree(path.parent, copied)
            with closing(sqlite3.connect((copied / path.name).resolve().as_uri() + '?mode=ro', uri=True)) as db:
                db.row_factory = sqlite3.Row
                integrity = [row[0] for row in db.execute('PRAGMA integrity_check')]
                if integrity != ['ok']:
                    raise ValueError('SQLite integrity check failed')
                return {'status': 'observed', 'integrity': integrity,
                        **{table: [dict(row) for row in db.execute('SELECT * FROM ' + table)]
                           for table in ('notes', 'folders', 'note_tags', 'deleted_items')}}
    except (sqlite3.Error, OSError, ValueError) as error:
        return {'status': 'error', 'error': str(error)}


def valid_parent(parent: str | None, folders: list[dict]) -> bool:
    return isinstance(parent, str) and parent != '__trash__' and (
        parent == '' or any(row.get('id') == parent for row in folders))


def content(row: dict | None) -> dict | None:
    return {key: row.get(key) for key in ('title', 'body')} if row is not None else None


def freshness_check(returned: list[dict], persisted: dict | None, refreshed: list[dict] | None,
                    expected_content: dict) -> dict:
    error = None
    if persisted != expected_content or refreshed != []:
        error = 'Freshness requires independently persisted edited content and a healthy empty explicit refresh'
    return business_check(TASK_IDS[3], {'cards': []}, {'cards': returned}, error=error)


def deletion_facts(database: dict, note_id: str, previous_links: list[dict]) -> dict:
    if database.get('status') != 'observed' or not note_id or not any(
            row.get('note_id') == note_id and row.get('tag_id') for row in previous_links):
        raise ValueError('Deletion oracle requires readable storage and a previously observed real association')
    return {'note_absent': not any(row.get('id') == note_id for row in database['notes']),
            'links_absent': not any(row.get('note_id') == note_id for row in database['note_tags']),
            'positive_receipt': any(row.get('item_id') == note_id and row.get('item_type') == 1 and
                                    isinstance(row.get('deleted_time'), (int, float)) and row['deleted_time'] > 0
                                    for row in database['deleted_items'])}


def foreground_verified(focus: str) -> bool:
    blocks = re.split(r'(?m)(?=^\s*Mission ID\s*#)', focus)
    return any(re.search(r'\[#?' + re.escape(BUNDLE) + r':entry:EntryAbility\]', block)
               and re.search(r'(?m)^\s*state\s*#FOREGROUND\b', block) for block in blocks)


def start_verified(start: str, focus: str) -> bool:
    return 'start ability successfully' in start.lower() and foreground_verified(focus)


def dialog_choice(evidence: dict, label: str) -> dict:
    alert = select_node(evidence, {'type': 'AlertDialog'})
    nodes = [node for node in evidence['nodes'] if node['path'].startswith(alert['path'] + '/')]
    candidates = [node for node in nodes if node.get('type') == 'Text' and node.get('text') == label]
    by_key = {node['key']: node for node in nodes}
    buttons = []
    for node in candidates:
        parent, seen = node.get('parent'), set()
        while parent in by_key and parent not in seen:
            seen.add(parent)
            if by_key[parent].get('type') == 'Button':
                buttons.append(node)
                break
            parent = by_key[parent].get('parent')
    candidates = buttons or candidates
    if not candidates:
        raise ValueError('Observed dialog label is absent')
    bottom = max(node['rect']['y'] for node in candidates)
    choices = [node for node in candidates if node['rect']['y'] == bottom]
    if len(choices) != 1:
        raise ValueError('Dialog action is ambiguous at the observed bottom action row')
    return choices[0]


def execute_tasks(tasks: list[tuple], progress=None) -> list[dict]:
    checks, stopped = [], None
    for identifier, operation in tasks:
        if stopped is not None:
            check = business_check(identifier, {'executed': True}, None,
                                   error='not executed after harness error: ' + stopped)
        else:
            try:
                check = operation()
                if not isinstance(check, dict) or check.get('id') != identifier or check.get('status') not in ('passed', 'failed', 'error'):
                    raise ValueError('Task did not produce its declared structured check')
                if check['status'] == 'error':
                    stopped = check.get('error') or identifier
            except Exception as error:
                stopped = str(error)
                check = business_check(identifier, {'executed': True}, None, error=stopped)
                check['traceback'] = traceback.format_exc()
        checks.append(check)
        if progress:
            progress(checks)
    return checks


def replacement_commands(value: str) -> list[list[str]]:
    if not isinstance(value, str) or len(value) > 400 or (value and any(
            re.fullmatch(r'[A-Za-z0-9_.@+-]{1,200}', line) is None for line in value.split('\n'))):
        raise ValueError('Input requires qualified nonempty safe ASCII lines; empty string clears')
    base = ['shell', 'uitest', 'uiInput']
    commands = [base + ['keyEvent', '2072', '2017']]
    if not value:
        return commands + [base + ['keyEvent', '2055']]
    for index, line in enumerate(value.split('\n')):
        if index:
            commands.append(base + ['keyEvent', '2054'])
        commands.append(base + ['text', line])
    return commands


def editor_fields(evidence: dict) -> dict:
    inputs = sorted([node for node in evidence['nodes'] if node.get('type') == 'TextInput'],
                    key=lambda node: node['rect']['y'])
    body = select_node(evidence, {'type': 'TextArea'})
    if len(inputs) != 2 or inputs[0]['rect']['y'] >= inputs[1]['rect']['y']:
        raise ValueError('Editor requires exactly two vertically distinct TextInputs')
    return {'title': inputs[0], 'body': body, 'tag': inputs[-1]}


def input_field(evidence: dict, role: str) -> dict:
    if role == 'search':
        return select_node(evidence, {'type': 'TextInput'})
    body = select_node(evidence, {'type': 'TextArea'})
    if role == 'body':
        return body
    inputs = [node for node in evidence['nodes'] if node.get('type') == 'TextInput']
    if role == 'title':
        found = [node for node in inputs if node['rect']['y'] + node['rect']['height'] <= body['rect']['y']]
    elif role == 'tag':
        button = select_node(evidence, {'type': 'Button', 'text': '添加标签'})
        found = [node for node in inputs if node.get('parent') and node['parent'] == button.get('parent')]
    else:
        raise ValueError('Unknown native input role')
    if len(found) != 1:
        raise ValueError('Native input role is missing or ambiguous: ' + role)
    return found[0]


def tag_attached(evidence: dict, tag: str) -> bool:
    return editor_fields(evidence)['tag'].get('text') == '' and any(
        node.get('type') == 'Text' and node.get('text') == '#' + tag for node in evidence['nodes'])


def list_cards(evidence: dict) -> list[dict]:
    cards = []
    for item in [node for node in evidence['nodes'] if node.get('type') == 'ListItem']:
        texts = sorted([node for node in evidence['nodes'] if node['path'].startswith(item['path'] + '/') and
                        node.get('type') == 'Text'], key=lambda node: (node['rect']['y'], node['rect']['x']))
        if not 1 <= len(texts) <= 2:
            raise ValueError('Note card must expose its observed title and optional body')
        cards.append({'title': texts[0]['text'], 'body': texts[1]['text'] if len(texts) == 2 else ''})
    return cards


def search_cards(evidence: dict) -> list[dict]:
    select_node(evidence, {'type': 'TextInput'})
    select_node(evidence, {'type': 'Button', 'text': '搜索'})
    select_node(evidence, {'type': 'Button', 'text': '← 返回'})
    return list_cards(evidence)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frozen_test_hashes() -> dict:
    paths = [Path(__file__), ROOT / 'tests/test_harmony_joplin.py',
             ROOT / 'docs/testing-first-20261018/harmony-business-contract.md',
             ROOT / 'haprepair/devices.py', ROOT / 'haprepair/evidence.py',
             ROOT / 'haprepair/pipeline.py', ROOT / 'scripts/stage6_native_qualify.py']
    return {path.relative_to(ROOT).as_posix(): sha256(path) for path in paths}


def hap_metadata(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        candidates = [name for name in archive.namelist() if name == 'module.json']
        if len(candidates) != 1:
            raise ValueError('HAP requires its actual unique module.json metadata')
        metadata = json.loads(archive.read(candidates[0]))
    if metadata.get('app', {}).get('bundleName') != BUNDLE:
        raise ValueError('Built HAP is not the fixed owned application')
    module = metadata.get('module', {})
    if module.get('mainElement') != 'EntryAbility' or not any(
            ability.get('name') == 'EntryAbility' and ability.get('exported') is True
            for ability in module.get('abilities', [])):
        raise ValueError('Built HAP has no exported EntryAbility')
    return metadata


def report_html(result: dict) -> str:
    escape = lambda value: html.escape(str(value), quote=True)
    rows = []
    for check in result['checks']:
        evidence = ' '.join(f'<a href="{escape(path)}">{escape(path)}</a>' for path in check.get('evidence', []))
        rows.append('<tr class="' + escape(check['status']) + '"><td>' + escape(check['id']) + '</td><td>' +
                    escape(check['status']) + '</td><td><pre>' + escape(json.dumps(check, ensure_ascii=False, indent=2)) +
                    '</pre>' + evidence + '</td></tr>')
    replay = ''.join('<tr><td>' + escape(action['id']) + '</td><td>' + escape(action.get('label', '')) +
                     '</td><td><pre>' + escape(json.dumps(action, ensure_ascii=False, indent=2)) + '</pre></td></tr>'
                     for action in result['actions'])
    screens = ''.join('<details><summary>' + escape(path) + '</summary><a href="' + escape(path) +
                      '">Raw PNG</a><p>CSS preview flipped vertically; original bytes retained.</p><img class="preview" src="' +
                      escape(path) + '"></details>' for path in result['screenshots'])
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Harmony native notes report</title>'
            '<style>body{font:15px system-ui;margin:32px;max-width:1500px;background:#f5f7fa;color:#182333}'
            'table{border-collapse:collapse;width:100%;background:white}td,th{padding:12px;border:1px solid #ccd4df;text-align:left}'
            'pre{white-space:pre-wrap;overflow-wrap:anywhere}.failed{background:#ffe3e3}.passed{background:#e3f4e9}'
            '.error{background:#fff0cd}.preview{max-width:330px;transform:scaleY(-1)}details{margin:12px 0}</style>'
            '<h1>Actual native Harmony notes</h1><p>Verdict: <strong>' + escape(result['verdict']) + '</strong></p>'
            '<p>Phone only. Tablet and other targets unverified. Native screenshot pixels are vertically inverted on this emulator; '
            'raw PNGs are preserved and this preview uses a labeled CSS flip. Hierarchy does not establish clipping or full visual correctness.</p>'
            '<p><a href="report.json">Complete JSON and frozen metadata</a></p><table><tr><th>Task</th><th>Status</th><th>Expected, actual and evidence</th></tr>' +
            ''.join(rows) + '</table><h2>Actual action replay</h2><table>' + replay + '</table><h2>Screenshots</h2>' + screens + '</html>')


class HarmonyRunner:
    """One fixed-bundle attended native run. No app imports, direct writes or model calls."""

    def __init__(self, source: Path, hap: Path, output: Path, target: str, reset_owned_app: bool):
        self.source, self.hap, self.output = source.resolve(), hap.resolve(), output.resolve()
        if not reset_owned_app or target != TARGET:
            raise ValueError('Explicit --reset-owned-app and the fixed owned target ' + TARGET + ' are required')
        if not self.source.is_dir() or not str(self.source).isascii() or not self.hap.is_file() or not str(self.hap).isascii():
            raise ValueError('Existing ASCII built source and built HAP paths are required')
        if self.output.exists() or not self.output.is_relative_to((ROOT / 'out').resolve()):
            raise ValueError('A fresh output directory strictly inside project/out is required')
        if self.output.is_relative_to(self.source):
            raise ValueError('Output cannot be part of the frozen application source')
        self.output.mkdir(parents=True)
        self.device = NativeDevice('harmony', self.output)
        self.device.target, self.device.bundle = target, BUNDLE
        self.capture_count, self.database_count = 0, 0
        self.task, self.ids, self.original_rows, self.previous_links = 'qualification', {}, {}, []
        self.result = {'started_at': timestamp(), 'platform': 'harmony', 'target': target, 'bundle': BUNDLE,
                       'device_scope': {'phone': 'pending', 'tablet': 'unverified', 'other': 'unverified'},
                       'source': str(self.source), 'source_hashes': tree_hashes(self.source, IGNORED),
                       'source_hash_ignored_names': sorted(IGNORED),
                       'test_hashes': frozen_test_hashes(), 'hap_sha256': sha256(self.hap),
                       'source_unchanged': None, 'tests_unchanged': None,
                       'fixtures': FIXTURES, 'tag': 'HapTestAlphaTag', 'checks': [], 'actions': [],
                       'screenshots': [], 'observations': [], 'databases': [], 'verdict': 'running',
                       'generation_requests': 0, 'screenshot_orientation': 'raw pixels vertically inverted; labeled CSS preview only'}
        for relative in self.result['test_hashes']:
            destination = self.output / 'frozen' / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)
        write_json(self.output / 'run-metadata-before-actions.json', self.result)
        self.persist()

    def persist(self, checks: list[dict] | None = None) -> None:
        if checks is not None:
            self.result['checks'] = checks
        write_json(self.output / 'report.json', self.result)
        (self.output / 'report.html').write_text(report_html(self.result), encoding='utf-8')

    def command(self, *args: str) -> str:
        text = self.device.command(*args)
        if re.search(r'(?im)^\s*(?:error:|\[fail\])|\bfailed\b|permission denied', text):
            raise RuntimeError('Native command reported failure; see command-' + f'{self.device.count:03}.json')
        if args[:3] == ('shell', 'uitest', 'uiInput') and 'No Error' not in text:
            raise RuntimeError('Native input lacks its positive acknowledgement; see command-' + f'{self.device.count:03}.json')
        return text

    def capture(self, label: str) -> dict:
        self.capture_count += 1
        folder = self.output / 'observations' / (f'{self.capture_count:04}-' + re.sub(r'[^A-Za-z0-9_-]', '-', label))
        evidence = self.device.snapshot(folder)
        evidence['hierarchy_observed_monotonic'] = time.monotonic()
        evidence['hierarchy_captured_at'] = timestamp()
        focus = self.command('shell', 'aa', 'dump', '-l')
        if not foreground_verified(focus):
            raise RuntimeError('Exact owned bundle is not the foreground native mission')
        self.device.screen(folder)
        relative = folder.relative_to(self.output).as_posix()
        evidence.update(target=TARGET, bundle=BUNDLE, foreground_dump=focus,
                        foreground_verified=True, captured_at=timestamp(), evidence=relative + '/evidence.json',
                        screenshot=relative + '/native.png', task=self.task)
        write_json(folder / 'evidence.json', evidence)
        self.result['observations'].append({'label': label, 'task': self.task, 'evidence': evidence['evidence']})
        self.result['screenshots'].append(evidence['screenshot'])
        return evidence

    def wait(self, label: str, predicate, timeout: float = 8) -> dict:
        deadline, last_error = time.monotonic() + timeout, None
        while True:
            evidence = self.capture(label)
            try:
                if predicate(evidence):
                    return evidence
            except (ValueError, KeyError, TypeError) as error:
                last_error = str(error)
            if time.monotonic() >= deadline:
                raise TimeoutError('Native semantic controls did not become ready: ' + label + '; ' + str(last_error))
            time.sleep(0.3)

    @staticmethod
    def main_ready(evidence: dict) -> bool:
        select_node(evidence, {'type': 'Button', 'text': '+ 新建笔记'})
        select_node(evidence, {'type': 'Button', 'text': '搜索'})
        return True

    @staticmethod
    def editor_ready(evidence: dict) -> bool:
        editor_fields(evidence)
        save = select_node(evidence, {'type': 'Button', 'text': '保存'})
        return save.get('enabled') is True

    def tap(self, label: str, selector: dict | None = None, choose=None) -> dict:
        def ready(evidence):
            node = choose(evidence) if choose else select_node(evidence, selector)
            return node.get('visible', True) and node.get('enabled', True)
        before = self.wait(label + '-before', ready)
        node = choose(before) if choose else select_node(before, selector)
        chosen = {'key': node['key']}
        argv = native_action('harmony', {'action': 'tap', 'selector': chosen}, before)
        action = {'id': len(self.result['actions']) + 1, 'task': self.task, 'label': label,
                  'action': 'tap', 'selector': chosen, 'node': node, 'argv': argv,
                  'physical_point': {'x': int(argv[-2]), 'y': int(argv[-1])},
                  'before': before['evidence'], 'command_log': f'command-{self.device.count + 1:03}.json',
                  'started_at': timestamp(), 'status': 'attempted', 'delivered': False}
        self.result['actions'].append(action)
        self.persist()
        self.last_tap_monotonic = time.monotonic()
        self.command(*argv)
        after = self.capture(label + '-after')
        action.update(after=after['evidence'], screenshot=after['screenshot'], status='executed', delivered=True, finished_at=timestamp())
        self.persist()
        return after

    def button(self, text: str) -> dict:
        return self.tap('button-' + text, {'type': 'Button', 'text': text})

    @staticmethod
    def keyboard_shown(evidence: dict) -> bool:
        return any(node['key'] in ('CanvasKeyboard', 'inputMethodPanel') or node['key'].startswith('keyboardPanel')
                   for node in evidence['nodes'])

    def fill(self, role: str, value: str) -> None:
        commands = replacement_commands(value)
        choose = lambda ev: input_field(ev, role)
        focused = self.tap('focus-' + role, choose=choose)
        selected = self.result['actions'][-1]['node']
        # IME panning prunes nodes and renumbers paths; reacquire by the same semantic role.
        # A router transition can temporarily blank a dump. Reacquire the real field before any text command.
        focused = self.wait('focused-' + role, lambda ev: choose(ev) is not None)
        field = choose(focused)
        if field.get('text') != selected.get('text'):
            raise RuntimeError('Focused field changed before replacement; refusing ambiguous input')
        action = {'id': len(self.result['actions']) + 1, 'task': self.task, 'label': 'replace-' + role,
                  'action': 'replace', 'value': value, 'argv': commands, 'started_at': timestamp(),
                  'before': focused['evidence'], 'selector': {'key': field['key']}, 'node': field,
                  'command_logs': [], 'status': 'attempted', 'delivered': False}
        self.result['actions'].append(action)
        self.persist()
        for argv in commands:
            action['command_logs'].append(f'command-{self.device.count + 1:03}.json')
            self.command(*argv)
        after = self.wait('input-' + role + '-readback', lambda ev: choose(ev).get('text') == value)
        action.update(after=after['evidence'], screenshot=after['screenshot'], actual_text=choose(after)['text'],
                      status='verified', delivered=True, finished_at=timestamp())
        if self.keyboard_shown(after):
            dismiss = {'id': len(self.result['actions']) + 1, 'task': self.task, 'label': 'dismiss-observed-keyboard',
                       'action': 'key', 'argv': ['shell', 'uitest', 'uiInput', 'keyEvent', 'Back'],
                       'before': after['evidence'], 'keyboard_observed': True, 'status': 'attempted',
                       'selector': {'key': next(node['key'] for node in after['nodes'] if node['key'] in
                                               ('CanvasKeyboard', 'inputMethodPanel') or node['key'].startswith('keyboardPanel'))},
                       'delivered': False,
                       'command_log': f'command-{self.device.count + 1:03}.json'}
            self.result['actions'].append(dismiss)
            self.command(*dismiss['argv'])
            after = self.wait('keyboard-dismissed', lambda ev: not self.keyboard_shown(ev) and choose(ev).get('text') == value)
            dismiss.update(after=after['evidence'], screenshot=after['screenshot'], status='verified', delivered=True)
        self.persist()

    def start(self) -> None:
        marker = self.command('shell', 'aa', 'start', '-a', 'EntryAbility', '-b', BUNDLE)
        focus = self.command('shell', 'aa', 'dump', '-l')
        if not start_verified(marker, focus):
            # Cold launch can precede the mission state transition; the marker itself may never be waived.
            if 'start ability successfully' not in marker.lower():
                raise RuntimeError('aa start did not explicitly report actual launch success')
            deadline = time.monotonic() + 8
            while not foreground_verified(focus) and time.monotonic() < deadline:
                time.sleep(0.3)
                focus = self.command('shell', 'aa', 'dump', '-l')
            if not foreground_verified(focus):
                raise RuntimeError('Started bundle never became exact foreground mission')
        self.wait('main-after-start', self.main_ready)

    def setup(self) -> None:
        metadata = hap_metadata(self.hap)
        api = self.command('shell', 'param', 'get', 'const.ohos.apiversion').strip()
        if api != '21':
            raise RuntimeError('Owned emulator must actually report API21')
        self.result['api_version'] = api
        self.result['hap_metadata'] = metadata
        uninstall = self.command('uninstall', BUNDLE)
        if not re.search(r'(?i)uninstall.*success|success.*uninstall', uninstall):
            raise RuntimeError('Fixed owned bundle reset did not report uninstall success')
        installed = self.command('install', str(self.hap))
        if not re.search(r'(?i)install.*success|success.*install', installed):
            raise RuntimeError('Built HAP did not report install success')
        raw = self.command('shell', 'bm', 'dump', '-n', BUNDLE)
        try:
            actual = json.loads(raw[raw.index('{'):raw.rindex('}') + 1])
        except (ValueError, json.JSONDecodeError) as error:
            raise RuntimeError('Actual installed bundle metadata was not JSON') from error
        # bm emits bundleInfo.name or bundleInfo.applicationInfo.bundleName, depending on this SDK.
        def values(obj, key):
            if isinstance(obj, dict):
                return [value for name, value in obj.items() if name == key] + [v for value in obj.values() for v in values(value, key)]
            if isinstance(obj, list):
                return [v for value in obj for v in values(value, key)]
            return []
        names = values(actual, 'bundleName') + values(actual, 'name')
        if BUNDLE not in names:
            raise RuntimeError('Actual installed bundle identity does not match the fixed application')
        self.result['installed_metadata'] = actual
        self.result['installed_byte_hash'] = {'status': 'unverified', 'sha256': None,
                                               'reason': 'Installed HAP bytes not yet observed readable'}
        hap_paths = values(actual, 'hapPath')
        for remote in hap_paths:
            if not isinstance(remote, str) or not re.fullmatch(r'/[A-Za-z0-9_./+-]+\.hap', remote):
                continue
            try:
                digest_text = self.command('shell', 'sha256sum', remote)
                match = re.match(r'^([0-9a-fA-F]{64})\s+', digest_text)
                if match:
                    self.result['installed_byte_hash'] = {'status': 'observed', 'sha256': match[1].lower(), 'path': remote,
                                                           'matches_built_hap': match[1].lower() == self.result['hap_sha256']}
                    if not self.result['installed_byte_hash']['matches_built_hap']:
                        raise ValueError('Readable installed HAP bytes differ from the selected build')
                    break
            except RuntimeError as error:
                self.result['installed_byte_hash']['reason'] = str(error)
        self.start()
        self.result['device_scope']['phone'] = 'actual-native-API21'
        self.persist()

    def database(self, label: str) -> dict:
        self.database_count += 1
        marker = self.command('shell', 'aa', 'force-stop', BUNDLE)
        if 'force stop process successfully' not in marker.lower():
            raise RuntimeError('Stable database capture requires explicit force-stop success')
        deadline = time.monotonic() + 6
        pid = self.command('shell', 'pidof', BUNDLE).strip()
        while pid and time.monotonic() < deadline:
            time.sleep(0.25)
            pid = self.command('shell', 'pidof', BUNDLE).strip()
        if pid:
            raise RuntimeError('App PID remains; refusing a live partial database snapshot')
        folder = self.output / (f'database-{self.database_count:02}-' + uuid.uuid4().hex[:8])
        with tempfile.TemporaryDirectory(prefix='HapTestHarmonyDB-') as temporary:
            local = Path(temporary) / 'rdb'
            if not str(local).isascii():
                raise ValueError('Database transfer requires a fresh ASCII temporary directory')
            receipt = self.command('file', 'recv', DATABASE_DIR, str(local))
            if 'FileTransfer finish' not in receipt or not local.is_dir():
                raise RuntimeError('Full physical rdb directory transfer was not observed')
            shutil.copytree(local, folder)
        databases = list(folder.rglob('joplin.db'))
        if len(databases) != 1:
            raise RuntimeError('Snapshot has no unique actual joplin.db')
        inventory = {path.relative_to(folder).as_posix(): {'size': path.stat().st_size, 'sha256': sha256(path)}
                     for path in folder.rglob('*') if path.is_file()}
        count = re.search(r'File count\s*=\s*(\d+)', receipt)
        if count is None or int(count[1]) != len(inventory):
            raise RuntimeError('Physical snapshot file inventory does not match its complete HDC transfer receipt')
        actual = read_database(databases[0])
        write_json(folder / 'database-observation.json', actual)
        record = {'label': label, 'task': self.task, 'remote': DATABASE_DIR, 'force_stop': marker,
                  'pid_absent': True, 'receipt': receipt, 'files': inventory,
                  'evidence': (folder / 'database-observation.json').relative_to(self.output).as_posix()}
        self.result['databases'].append(record)
        self.persist()
        if actual.get('status') != 'observed':
            raise RuntimeError('Independent read-only SQLite observation failed: ' + actual.get('error', 'unknown'))
        self.start()  # Every stable snapshot resets navigation to the actual main page.
        return actual

    @staticmethod
    def find(database: dict, *, title: str | None = None, note_id: str | None = None) -> dict | None:
        rows = [row for row in database['notes'] if row.get('id') == note_id] if note_id is not None else [
            row for row in database['notes'] if row.get('title') == title]
        if len(rows) > 1:
            raise ValueError('Fixture identity is ambiguous in the independent database')
        return rows[0] if rows else None

    def remember(self, database: dict, key: str) -> dict | None:
        row = self.find(database, title=FIXTURES[key]['title'])
        self.ids[key] = row.get('id') if row else None
        self.original_rows[key] = row
        return row

    def create(self, fixture: str, tag: bool = False) -> None:
        self.wait('main-before-create-' + fixture, self.main_ready)
        self.button('+ 新建笔记')
        self.observe_editor_content('editor-after-create-' + fixture, {'title': '无标题', 'body': ''})
        self.fill('title', FIXTURES[fixture]['title'])
        self.fill('body', FIXTURES[fixture]['body'])
        if tag:
            self.fill('tag', 'HapTestAlphaTag')
            self.button('添加标签')
            self.wait('real-tag-visible', lambda ev: tag_attached(ev, 'HapTestAlphaTag'))
        self.save_back()

    def save_back(self) -> dict:
        self.button('保存')
        self.wait('save-finished-editor-controls', self.editor_ready)
        return self.button('← 返回')

    def open_note(self, title: str, *, required: bool = True) -> dict | None:
        deadline = time.monotonic() + 8
        while True:
            evidence = self.wait('main-before-open', self.main_ready)
            matching = [node for node in evidence['nodes'] if node.get('type') == 'Text' and node.get('text') == title]
            if len(matching) > 1:
                raise ValueError('Native note title selector is ambiguous')
            if matching:
                self.tap('open-' + title, {'type': 'Text', 'text': title})
                expected = next(fixture for fixture in FIXTURES.values() if fixture['title'] == title)
                _, _, final = self.observe_editor_content('editor-loaded-' + title, expected)
                return final
            if time.monotonic() >= deadline:
                if required:
                    raise ValueError('Required persisted note is absent from actual All view: ' + title)
                return None
            time.sleep(0.3)

    def editor_content(self, evidence: dict) -> dict:
        fields = editor_fields(evidence)
        return {key: fields[key]['text'] for key in ('title', 'body')}

    def observe_editor_content(self, label: str, expected: dict, timeout: float = 8) -> tuple[dict, dict, dict]:
        first = self.wait(label + '-controls', self.editor_ready)
        deadline, last = time.monotonic() + timeout, first
        immediate = actual = self.editor_content(first)
        readable = True
        while actual != expected and time.monotonic() < deadline:
            time.sleep(0.3)
            last = self.capture(label + '-content')
            try:
                actual = self.editor_content(last)
                readable = True
            except ValueError:
                readable = False
        if not readable:
            raise RuntimeError('Editor content could not be observed within the bound: ' + label)
        self.result.setdefault('editor_loads', []).append({'task': self.task, 'label': label,
            'expected': expected, 'immediate_content': immediate, 'final_content': actual,
            'immediate_evidence': first['evidence'], 'final_evidence': last['evidence'],
            'bound_seconds': timeout})
        self.persist()
        return actual, first, last

    def reopened_content(self, title: str, *, required: bool = True) -> dict | None:
        evidence = self.open_note(title, required=required)
        if evidence is None:
            return None
        actual = self.editor_content(evidence)
        self.button('← 返回')
        self.wait('main-after-reopen', self.main_ready)
        return actual

    def observe_cards(self, label: str, expected: list[dict], timeout: float = 8,
                      initial: dict | None = None, since: float | None = None) -> tuple[list[dict], dict, dict]:
        try:
            if initial is None:
                raise ValueError('No initial native capture')
            search_cards(initial)
            first = initial
        except ValueError:
            first = self.wait(label + '-semantic-page', lambda ev: search_cards(ev) is not None)
        deadline, last = (since if since is not None else time.monotonic()) + timeout, first
        while search_cards(last) != expected and time.monotonic() < deadline:
            time.sleep(0.3)
            last = self.wait(label + '-bounded-observation', lambda ev: search_cards(ev) is not None)
        return search_cards(last), first, last

    def explicit_search(self, query: str, expected: list[dict]) -> list[dict]:
        self.fill('search', query)
        self.button('搜索')
        cards, _, _ = self.observe_cards('explicit-query-' + (query or 'empty'), expected)
        return cards

    def check(self, index: int, expected: dict, actual: dict, start_observation: int) -> dict:
        check = business_check(TASK_IDS[index], expected, actual)
        check['evidence'] = [row['evidence'] for row in self.result['observations'][start_observation:]]
        check['evidence'] += [row['evidence'] for row in self.result['databases'] if row['task'] == self.task]
        check['action_ids'] = [row['id'] for row in self.result['actions'] if row['task'] == self.task]
        return check

    def task_create(self) -> dict:
        start = len(self.result['observations'])
        self.create('A', tag=True)
        ui = self.reopened_content(FIXTURES['A']['title'], required=False)
        db = self.database('created-A')
        row = self.remember(db, 'A')
        self.previous_links = [link for link in db['note_tags'] if row and link.get('note_id') == row['id'] and link.get('tag_id')]
        expected = {'reopened': FIXTURES['A'], 'stored': FIXTURES['A'], 'parent': '', 'deleted_time': 0,
                    'real_association': True, 'positive_timestamps': True, 'nonempty_id': True}
        actual = {'reopened': ui, 'stored': content(row), 'parent': row.get('parent_id') if row else None,
                  'deleted_time': row.get('deleted_time') if row else None, 'real_association': bool(self.previous_links),
                  'positive_timestamps': bool(row and row.get('created_time', 0) > 0 and row.get('updated_time', 0) > 0),
                  'nonempty_id': bool(row and row.get('id'))}
        return self.check(0, expected, actual, start)

    def task_edit(self) -> dict:
        start = len(self.result['observations'])
        if not self.ids.get('A'):
            raise ValueError('Edit requires the independently retained original A identity')
        self.open_note(FIXTURES['A']['title'])
        self.fill('title', FIXTURES['A_edit']['title'])
        self.fill('body', FIXTURES['A_edit']['body'])
        self.save_back()
        db = self.database('edited-A-cold-restart')
        row = self.find(db, note_id=self.ids['A'])
        ui = self.reopened_content(FIXTURES['A_edit']['title'], required=False)
        original = self.original_rows['A']
        expected = {'reopened_after_restart': FIXTURES['A_edit'], 'stored': FIXTURES['A_edit'], 'id': self.ids['A'],
                    'created_time': original['created_time'], 'updated_positive_nondecreasing': True}
        actual = {'reopened_after_restart': ui, 'stored': content(row), 'id': row.get('id') if row else None,
                  'created_time': row.get('created_time') if row else None,
                  'updated_positive_nondecreasing': bool(row and row.get('updated_time', 0) > 0 and
                                                        row['updated_time'] >= original['updated_time'])}
        return self.check(1, expected, actual, start)

    def task_search(self) -> dict:
        start = len(self.result['observations'])
        self.create('H')
        self.create('B')
        initial = self.database('search-fixtures')
        self.remember(initial, 'H')
        self.remember(initial, 'B')
        if not self.ids.get('H') or not self.ids.get('B'):
            raise ValueError('Search workflow requires independently retained H/B fixture identities')
        self.button('搜索')
        self.wait('search-page', lambda ev: search_cards(ev) is not None)
        actual = {}
        for name, query, expected in [('title_only', FIXTURES['B']['title'], [FIXTURES['B']]),
                                      ('body_only', 'NeedleHapTestDelta', [FIXTURES['B']]),
                                      ('nonmatching', 'HapTestNoMatchToken', []), ('empty', '', [])]:
            actual[name] = self.explicit_search(query, expected)
        active = self.explicit_search('NeedleHapTestDelta', [FIXTURES['B']])
        if active != [FIXTURES['B']]:
            raise ValueError('Freshness experiment requires the actual matched B card before editing')
        self.tap('open-search-result-B', {'type': 'Text', 'text': FIXTURES['B']['title']})
        self.observe_editor_content('search-result-editor', FIXTURES['B'])
        self.fill('title', FIXTURES['B_edit']['title'])
        self.fill('body', FIXTURES['B_edit']['body'])
        return_capture = self.save_back()
        return_started = self.last_tap_monotonic
        returned, first, last = self.observe_cards('automatic-return-no-search-pressed', [],
                                                  initial=return_capture, since=return_started)
        active_query = select_node(last, {'type': 'TextInput'})['text']
        # Capture the stale return and healthy explicit refresh BEFORE stopping/restarting the app.
        self.button('搜索')
        refreshed, refresh_first, refresh_last = self.observe_cards('healthy-explicit-refresh', [])
        actual['post_edit_explicit_refresh'] = refreshed
        db = self.database('edited-B-after-stale-and-refresh-captures')
        edited = self.find(db, note_id=self.ids['B'])
        actual['stored_B_edit'] = content(edited)
        actual['healthy_fixture'] = content(self.find(db, note_id=self.ids['H']))
        self.cached_freshness = freshness_check(returned, content(edited), refreshed, FIXTURES['B_edit'])
        elapsed = last['hierarchy_observed_monotonic'] - return_started
        # An empty card list first observed after the deadline cannot prove the <=8s requirement.
        if self.cached_freshness['status'] != 'error':
            self.cached_freshness['expected']['fresh_within_bound'] = True
            self.cached_freshness['actual']['fresh_within_bound'] = returned == [] and elapsed <= 8
            passed = self.cached_freshness['actual'] == self.cached_freshness['expected']
            self.cached_freshness.update(passed=passed, status='passed' if passed else 'failed')
        if active_query != 'NeedleHapTestDelta':
            self.cached_freshness = business_check(TASK_IDS[3], {'active_query': 'NeedleHapTestDelta'}, None,
                                                   error='Return no longer exposes the original active query')
        self.cached_freshness.update(active_query=active_query, immediate_cards=search_cards(first), bounded_final_cards=returned,
                                     persisted=content(edited), refreshed_cards=refreshed,
                                     observation_bound_seconds=8,
                                     bounded_final_observed_seconds_after_back=elapsed,
                                     evidence=[first['evidence'], last['evidence'], refresh_first['evidence'], refresh_last['evidence'],
                                               self.result['databases'][-1]['evidence']],
                                     action_ids=[row['id'] for row in self.result['actions'] if row['task'] == self.task])
        expected = {'title_only': [FIXTURES['B']], 'body_only': [FIXTURES['B']], 'nonmatching': [], 'empty': [],
                    'post_edit_explicit_refresh': [], 'stored_B_edit': FIXTURES['B_edit'], 'healthy_fixture': FIXTURES['H']}
        return self.check(2, expected, actual, start)

    def task_freshness(self) -> dict:
        return self.cached_freshness

    def deletion_dialog(self, label: str) -> None:
        self.button('删除')
        self.tap('dialog-' + label, choose=lambda ev: dialog_choice(ev, label))

    def task_cancel(self) -> dict:
        start = len(self.result['observations'])
        if not self.previous_links:
            raise ValueError('Cancel retention requires A\'s observed nonempty association baseline')
        self.open_note(FIXTURES['A_edit']['title'])
        self.deletion_dialog('取消')
        ui = self.editor_content(self.wait('editor-after-cancel', self.editor_ready))
        self.button('← 返回')
        db = self.database('cancel-A')
        row = self.find(db, note_id=self.ids['A'])
        links = [link for link in db['note_tags'] if link.get('note_id') == self.ids['A']]
        same_links = sorted(links, key=lambda link: str(link.get('id'))) == sorted(self.previous_links, key=lambda link: str(link.get('id')))
        expected = {'reopened': FIXTURES['A_edit'], 'stored': FIXTURES['A_edit'], 'id': self.ids['A'],
                    'nonempty_same_associations': True}
        actual = {'reopened': ui, 'stored': content(row), 'id': row.get('id') if row else None,
                  'nonempty_same_associations': bool(links) and same_links}
        return self.check(4, expected, actual, start)

    def task_delete(self) -> dict:
        start = len(self.result['observations'])
        if not self.previous_links:
            raise ValueError('Hard-delete cleanup requires a real observed association baseline')
        self.open_note(FIXTURES['A_edit']['title'])
        self.deletion_dialog('删除')
        main = self.wait('main-after-confirm-delete', self.main_ready)
        all_absent = not any(node.get('text') == FIXTURES['A_edit']['title'] for node in main['nodes'])
        self.button('搜索')
        self.wait('search-after-delete', lambda ev: search_cards(ev) is not None)
        search = self.explicit_search(FIXTURES['A_edit']['title'], [])
        self.button('← 返回')
        db = self.database('confirmed-hard-delete-A')
        actual = deletion_facts(db, self.ids['A'], self.previous_links)
        actual.update(refreshed_all_absent=all_absent, refreshed_search=search)
        expected = {'note_absent': True, 'links_absent': True, 'positive_receipt': True,
                    'refreshed_all_absent': True, 'refreshed_search': []}
        return self.check(5, expected, actual, start)

    def task_trash(self) -> dict:
        start = len(self.result['observations'])
        self.wait('main-before-trash', self.main_ready)
        self.tap('select-trash', {'type': 'Text', 'text': '回收站'})
        trash = self.wait('actual-empty-trash', lambda ev: self.main_ready(ev) and
                          len([node for node in ev['nodes'] if node.get('type') == 'Text' and node.get('text') == '回收站']) == 2)
        if list_cards(trash) != [] or not any(node.get('text') == '暂无笔记' for node in trash['nodes']):
            raise ValueError('Trash-creation experiment requires the actual empty trash view')
        self.create('T')
        db = self.database('UI-created-from-trash-T')
        row = self.remember(db, 'T')
        healthy = self.find(db, note_id=self.ids['H'])
        ui = self.reopened_content(FIXTURES['T']['title'], required=False)
        expected = {'stored': FIXTURES['T'], 'reopened': FIXTURES['T'], 'deleted_time': 0,
                    'valid_root_or_real_folder_parent': True, 'healthy_parent': ''}
        actual = {'stored': content(row), 'reopened': ui, 'deleted_time': row.get('deleted_time') if row else None,
                  'valid_root_or_real_folder_parent': bool(row and valid_parent(row.get('parent_id'), db['folders'])),
                  'healthy_parent': healthy.get('parent_id') if healthy else None}
        check = self.check(6, expected, actual, start)
        check['observed_parent'] = row.get('parent_id') if row else None
        check['real_folder_ids'] = [folder.get('id') for folder in db['folders']]
        return check

    def task_survival(self) -> dict:
        start = len(self.result['observations'])
        db = self.database('final-cold-restart-survival')
        h = self.find(db, note_id=self.ids['H'])
        b = self.find(db, note_id=self.ids['B'])
        t = self.find(db, note_id=self.ids.get('T')) if self.ids.get('T') else None
        ui_h = self.reopened_content(FIXTURES['H']['title'], required=False)
        ui_b = self.reopened_content(FIXTURES['B_edit']['title'], required=False)
        main = self.wait('final-main', self.main_ready)
        expected = {'healthy_UI': FIXTURES['H'], 'healthy_storage': FIXTURES['H'], 'healthy_id': self.ids['H'],
                    'edited_B_UI': FIXTURES['B_edit'], 'edited_B_storage': FIXTURES['B_edit'], 'B_id': self.ids['B'],
                    'A_absent_storage': True, 'A_absent_UI': True, 'trash_content_survives': FIXTURES['T']}
        actual = {'healthy_UI': ui_h, 'healthy_storage': content(h), 'healthy_id': h.get('id') if h else None,
                  'edited_B_UI': ui_b, 'edited_B_storage': content(b), 'B_id': b.get('id') if b else None,
                  'A_absent_storage': self.find(db, note_id=self.ids['A']) is None,
                  'A_absent_UI': not any(node.get('text') in (FIXTURES['A']['title'], FIXTURES['A_edit']['title']) for node in main['nodes']),
                  'trash_content_survives': content(t)}
        return self.check(7, expected, actual, start)

    def run(self) -> dict:
        try:
            self.setup()
            methods = [self.task_create, self.task_edit, self.task_search, self.task_freshness,
                       self.task_cancel, self.task_delete, self.task_trash, self.task_survival]
            def invoke(identifier, operation):
                def run_task():
                    self.task = identifier
                    return operation()
                return run_task
            execute_tasks([(identifier, invoke(identifier, method)) for identifier, method in zip(TASK_IDS, methods)], self.persist)
        except Exception as error:
            self.result['harness_error'] = str(error)
            self.result['traceback'] = traceback.format_exc()
            self.result['checks'] = [business_check(identifier, {'executed': True}, None,
                                                    error='not executed after qualification error: ' + str(error)) for identifier in TASK_IDS]
        finally:
            try:
                self.result['source_hashes_after'] = tree_hashes(self.source, IGNORED)
                self.result['test_hashes_after'] = frozen_test_hashes()
                self.result['source_unchanged'] = self.result['source_hashes_after'] == self.result['source_hashes']
                self.result['tests_unchanged'] = self.result['test_hashes_after'] == self.result['test_hashes']
            except Exception as error:
                self.result['hash_error'] = str(error)
                self.result['source_unchanged'], self.result['tests_unchanged'] = False, False
            checks = self.result['checks']
            if (not self.result['source_unchanged'] or not self.result['tests_unchanged'] or
                    len(checks) != 8 or any(check['status'] == 'error' for check in checks) or not self.result['actions'] or
                    any(action.get('delivered') is not True for action in self.result['actions'])):
                self.result['verdict'] = 'error'
            else:
                self.result['verdict'] = 'failed' if any(check['status'] == 'failed' for check in checks) else 'passed'
            self.result['finished_at'] = timestamp()
            self.persist()
        return self.result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--hap', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--target', default=TARGET, choices=[TARGET])
    parser.add_argument('--reset-owned-app', action='store_true', required=True)
    args = parser.parse_args()
    result = HarmonyRunner(args.source, args.hap, args.out, args.target, args.reset_owned_app).run()
    print(json.dumps({'verdict': result['verdict'], 'checks': {check['id']: check['status'] for check in result['checks']},
                      'report': str(args.out.resolve() / 'report.html')}, ensure_ascii=True, indent=2))
    return 0 if result['verdict'] == 'passed' else (1 if result['verdict'] == 'failed' else 2)


if __name__ == '__main__':
    raise SystemExit(main())
