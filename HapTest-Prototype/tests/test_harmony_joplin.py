"""Fail-closed business/data checks for the real Harmony notes runner."""
import importlib.util
import hashlib
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile
import json

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/consistency_harmony_joplin.py'
driver = None
if SCRIPT.is_file():
    spec = importlib.util.spec_from_file_location('consistency_harmony_joplin', SCRIPT)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)


class HarmonyNotesGuards(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(driver, 'Harmony native business runner is missing')

    def test_missing_or_failed_observation_cannot_pass(self):
        for actual, error in ((None, None), ({}, 'device offline')):
            check = driver.business_check('save', {'title': 'expected'}, actual, error=error)
            self.assertIsNone(check['passed'])
            self.assertEqual(check['status'], 'error')

    def test_exact_body_mismatch_is_a_business_failure(self):
        expected = {'title': 'sample', 'body': 'LineOne\nLineTwo'}
        check = driver.business_check('reopen', expected, dict(expected, body='LineOne'))
        self.assertIs(check['passed'], False)
        self.assertEqual(check['status'], 'failed')

    def test_missing_database_is_unknown_and_never_created(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'missing.db'
            result = driver.read_database(path)
            self.assertEqual(result['status'], 'error')
            self.assertFalse(path.exists())

    def test_database_is_read_only_and_exposes_real_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'joplin.db'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE notes(id TEXT, parent_id TEXT, title TEXT, body TEXT, deleted_time INTEGER)')
                db.execute('INSERT INTO notes VALUES (?,?,?,?,?)', ('n1', '', 'Title', 'Body', 0))
                for table in ('folders', 'note_tags', 'deleted_items'):
                    db.execute('CREATE TABLE ' + table + '(id TEXT)')
                db.commit()
            before = path.read_bytes()
            result = driver.read_database(path)
            self.assertEqual(result['status'], 'observed')
            self.assertEqual(result['integrity'], ['ok'])
            self.assertEqual(result['notes'][0]['title'], 'Title')
            self.assertEqual(path.read_bytes(), before)

    def test_corrupt_database_cannot_be_an_empty_success(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'joplin.db'
            path.write_bytes(b'not a SQLite database')
            self.assertEqual(driver.read_database(path)['status'], 'error')

    def test_empty_expectations_cannot_vacuously_pass(self):
        self.assertEqual(driver.business_check('empty', {}, {})['status'], 'error')
        self.assertEqual(driver.business_check('missing', {'saved': True}, {})['status'], 'error')

    def test_parent_is_independent_root_or_existing_real_folder(self):
        folders = [{'id': 'real'}]
        self.assertTrue(driver.valid_parent('', folders))
        self.assertTrue(driver.valid_parent('real', folders))
        for parent in ('__trash__', 'missing', None):
            self.assertFalse(driver.valid_parent(parent, folders))

    def test_stale_result_requires_persisted_edit_and_healthy_refresh(self):
        expected = {'title': 'Charlie', 'body': 'New\nBody'}
        stale = [{'title': 'Bravo', 'body': 'Old'}]
        for persisted, refreshed in ((None, []), (expected, stale), ({'title': 'wrong'}, [])):
            self.assertEqual(driver.freshness_check(stale, persisted, refreshed, expected)['status'], 'error')
        self.assertEqual(driver.freshness_check(stale, expected, [], expected)['status'], 'failed')
        self.assertEqual(driver.freshness_check([], expected, [], expected)['status'], 'passed')

    def test_deletion_cleanup_requires_an_observed_association(self):
        db = {'status': 'observed', 'notes': [], 'note_tags': [],
              'deleted_items': [{'item_type': 1, 'item_id': 'n1', 'deleted_time': 123}]}
        with self.assertRaises(ValueError):
            driver.deletion_facts(db, 'n1', [])
        facts = driver.deletion_facts(db, 'n1', [{'id': 'link1', 'note_id': 'n1', 'tag_id': 'tag1'}])
        self.assertEqual(facts, {'note_absent': True, 'links_absent': True, 'positive_receipt': True})

    def test_start_requires_success_marker_and_exact_foreground(self):
        good = 'Mission ID #37 mission name #[cn.lancenas.joplinhap:entry:EntryAbility]\n state #FOREGROUND'
        self.assertTrue(driver.start_verified('start ability successfully.', good))
        for start, focus in (('error: failed', good), ('start ability successfully.', good.replace('joplinhap:', 'joplinhap.fake:')),
                             ('start ability successfully.', good.replace('FOREGROUND', 'BACKGROUND'))):
            self.assertFalse(driver.start_verified(start, focus))

    def test_dialog_confirmation_does_not_select_title_or_editor_delete(self):
        nodes = [self.node('editor', 'Button', '删除', 20), self.node('dialog', 'AlertDialog', '删除确定删除笔记', 100),
                 self.node('title', 'Text', '删除', 110, 'dialog/title'),
                 self.node('confirm', 'Text', '删除', 300, 'dialog/actions/confirm')]
        self.assertEqual(driver.dialog_choice({'nodes': nodes}, '删除')['key'], 'confirm')
        nodes.append(self.node('ambiguous', 'Text', '删除', 300, 'dialog/actions/ambiguous'))
        with self.assertRaises(ValueError):
            driver.dialog_choice({'nodes': nodes}, '删除')

    @staticmethod
    def node(key, kind, text, y, path=None):
        return {'key': key, 'type': kind, 'text': text, 'path': path or key,
                'parent': None, 'rect': {'x': 0, 'y': y, 'width': 100, 'height': 30},
                'visible': True, 'enabled': True}

    def test_failed_business_check_continues_but_harness_error_stops(self):
        seen = []
        def fail():
            seen.append('fail')
            return driver.business_check('one', {'ok': True}, {'ok': False})
        def crash():
            seen.append('crash')
            raise RuntimeError('offline')
        def unreachable():
            seen.append('unreachable')
        checks = driver.execute_tasks([('one', fail), ('two', crash), ('three', unreachable)])
        self.assertEqual(seen, ['fail', 'crash'])
        self.assertEqual([row['status'] for row in checks], ['failed', 'error', 'error'])
        self.assertIn('not executed', checks[2]['error'])

    def test_title_and_body_search_controls_use_disjoint_tokens(self):
        fixture = driver.FIXTURES['B']
        self.assertNotIn(fixture['title'], fixture['body'])
        self.assertNotIn(fixture['body'].split('\n')[0], fixture['title'])

    def test_actual_api21_mission_prefix_is_supported(self):
        dump = 'Mission ID #37 mission name #[#cn.lancenas.joplinhap:entry:EntryAbility]\n state #FOREGROUND\n app state #FOREGROUND'
        self.assertTrue(driver.foreground_verified(dump))

    def test_app_foreground_does_not_replace_ability_foreground(self):
        dump = 'Mission ID #37 mission name #[cn.lancenas.joplinhap:entry:EntryAbility]\n state #BACKGROUND\n app state #FOREGROUND'
        self.assertFalse(driver.foreground_verified(dump))

    def test_background_bundle_cannot_borrow_another_mission_foreground(self):
        dump = ('Mission ID #1 mission name #[cn.lancenas.joplinhap:entry:EntryAbility]\n state #BACKGROUND\n'
                'Mission ID #2 mission name #[com.other:entry:EntryAbility]\n state #FOREGROUND')
        self.assertFalse(driver.foreground_verified(dump))

    def test_replace_commands_preserve_multiline_and_clear_without_point_input(self):
        commands = driver.replacement_commands('FirstLine\nSecondLine')
        self.assertEqual(commands[0], ['shell', 'uitest', 'uiInput', 'keyEvent', '2072', '2017'])
        self.assertIn(['shell', 'uitest', 'uiInput', 'keyEvent', '2054'], commands)
        self.assertNotIn('inputText', str(commands))
        self.assertEqual(driver.replacement_commands('')[-1][-1], '2055')
        for unsafe in ('abc;rm', 'has spaces', 'Chinese中文', 'a\n\nlast'):
            with self.assertRaises(ValueError):
                driver.replacement_commands(unsafe)

    def test_editor_fields_use_geometry_and_reject_duplicate_title_position(self):
        nodes = [self.node('tag', 'TextInput', '', 900), self.node('body', 'TextArea', 'Body', 400),
                 self.node('title', 'TextInput', 'Title', 100)]
        self.assertEqual(driver.editor_fields({'nodes': nodes})['title']['key'], 'title')
        nodes.append(self.node('other', 'TextInput', '', 100))
        with self.assertRaises(ValueError):
            driver.editor_fields({'nodes': nodes})

    def test_search_cards_are_whole_observed_listitems_and_require_search_controls(self):
        nodes = [self.node('input', 'TextInput', 'query', 100), self.node('search', 'Button', '搜索', 100),
                 self.node('back', 'Button', '← 返回', 100), self.node('card', 'ListItem', '', 300),
                 self.node('title', 'Text', 'Title', 320, 'card/title'),
                 self.node('body', 'Text', 'One\nTwo', 360, 'card/body')]
        self.assertEqual(driver.search_cards({'nodes': nodes}), [{'title': 'Title', 'body': 'One\nTwo'}])
        with self.assertRaises(ValueError):
            driver.search_cards({'nodes': []})

    def test_tap_delivery_requires_command_and_fresh_after_capture(self):
        runner = driver.HarmonyRunner.__new__(driver.HarmonyRunner)
        node = self.node('tap', 'Button', 'Go', 100)
        before = {'nodes': [node], 'viewport': {'width': 500, 'height': 500}, 'evidence': 'before/evidence.json'}
        after = dict(before, evidence='after/evidence.json', screenshot='after/native.png')
        runner.result, runner.task, runner.device = {'actions': []}, 'test', SimpleNamespace(count=0)
        runner.wait = lambda *args: before
        runner.command = lambda *args: 'No Error'
        runner.persist = lambda: None
        def broken_capture(label):
            raise RuntimeError('capture failed')
        runner.capture = broken_capture
        with self.assertRaises(RuntimeError):
            runner.tap('go', {'key': 'tap'})
        self.assertIs(runner.result['actions'][0]['delivered'], False)
        runner.capture = lambda label: after
        runner.tap('go', {'key': 'tap'})
        action = runner.result['actions'][-1]
        self.assertIs(action['delivered'], True)
        self.assertEqual((action['before'], action['after']), ('before/evidence.json', 'after/evidence.json'))
        self.assertTrue(action['argv'])

    def test_qualification_failure_still_writes_eight_error_tasks_and_frozen_metadata(self):
        with tempfile.TemporaryDirectory(prefix='HapTestGuard-') as source_temp, tempfile.TemporaryDirectory(
                prefix='harmony-guard-', dir=ROOT / 'out') as output_temp:
            source = Path(source_temp)
            (source / 'business.ets').write_text('unchanged', encoding='utf-8')
            hap = source / 'sample.hap'
            hap.write_bytes(b'dummy-never-installed')
            runner = driver.HarmonyRunner(source, hap, Path(output_temp) / 'run', driver.TARGET, True)
            def rejected_setup():
                raise RuntimeError('guarded qualification failure')
            runner.setup = rejected_setup
            result = runner.run()
            self.assertEqual(result['verdict'], 'error')
            self.assertEqual([row['id'] for row in result['checks']], list(driver.TASK_IDS))
            self.assertTrue(all(row['status'] == 'error' for row in result['checks']))
            self.assertTrue(result['source_unchanged'])
            self.assertTrue(result['tests_unchanged'])
            self.assertTrue((runner.output / 'report.html').is_file())
            self.assertTrue((runner.output / 'run-metadata-before-actions.json').is_file())

    def test_hap_identity_comes_from_the_actual_built_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            hap = Path(temp) / 'wrong.hap'
            metadata = {'app': {'bundleName': 'another.app'}, 'module': {'mainElement': 'EntryAbility'}}
            with zipfile.ZipFile(hap, 'w') as archive:
                archive.writestr('module.json', json.dumps(metadata))
            with self.assertRaises(ValueError):
                driver.hap_metadata(hap)

    def test_native_input_needs_positive_acknowledgement(self):
        runner = driver.HarmonyRunner.__new__(driver.HarmonyRunner)
        runner.device = SimpleNamespace(command=lambda *args: '', count=1)
        with self.assertRaises(RuntimeError):
            runner.command('shell', 'uitest', 'uiInput', 'text', 'Token')
        runner.device.command = lambda *args: 'No Error\r\n'
        self.assertIn('No Error', runner.command('shell', 'uitest', 'uiInput', 'text', 'Token'))

    def test_attached_tag_requires_rendered_chip_and_cleared_tag_field(self):
        nodes = [self.node('title', 'TextInput', 'Title', 100), self.node('body', 'TextArea', 'Body', 300),
                 self.node('tag', 'TextInput', 'HapTestAlphaTag', 700)]
        self.assertFalse(driver.tag_attached({'nodes': nodes}, 'HapTestAlphaTag'))
        nodes[-1]['text'] = ''
        nodes.append(self.node('chip', 'Text', '#HapTestAlphaTag', 800))
        self.assertTrue(driver.tag_attached({'nodes': nodes}, 'HapTestAlphaTag'))

    def test_focused_input_can_be_read_when_keyboard_hides_the_other_input(self):
        runner = driver.HarmonyRunner.__new__(driver.HarmonyRunner)
        full = self.editor_snapshot('Old', 'Body', 'full/evidence.json')
        focused = dict(full, nodes=[n for n in full['nodes'] if n['key'] != 'tag'], evidence='focused/evidence.json')
        focused['nodes'].append(self.node('CanvasKeyboard', 'Keyboard', '', 1000))
        changed = dict(focused, nodes=[dict(n, text='New') if n['key'] == 'title' else n for n in focused['nodes']],
                       evidence='typed/evidence.json', screenshot='typed/native.png')
        dismissed = self.editor_snapshot('New', 'Body', 'dismissed/evidence.json')
        dismissed['screenshot'] = 'dismissed/native.png'
        runner.result, runner.task, runner.device = {'actions': []}, 'test', SimpleNamespace(count=0)
        def tap(label, choose):
            runner.result['actions'].append({'node': choose(full), 'delivered': True})
            return focused
        samples = iter((focused, changed, dismissed))
        def wait(label, predicate):
            evidence = next(samples)
            self.assertTrue(predicate(evidence))
            return evidence
        runner.tap, runner.wait, runner.persist = tap, wait, lambda: None
        runner.command = lambda *args: 'No Error'
        try:
            runner.fill('title', 'New')
        except ValueError as error:
            self.fail('Focused input must not require the keyboard-hidden sibling: ' + str(error))
        self.assertTrue(all(a['delivered'] for a in runner.result['actions']))

    def test_tag_input_is_reacquired_after_keyboard_prunes_and_renumbers_the_tree(self):
        runner = driver.HarmonyRunner.__new__(driver.HarmonyRunner)
        full = self.editor_snapshot('Title', 'Body', 'full/evidence.json')
        full['nodes'][-2]['parent'] = 'tag-row'
        full['nodes'].append(dict(self.node('attach', 'Button', '添加标签', 800), parent='tag-row'))
        tag = dict(self.node('new-tag-path', 'TextInput', '', 700), parent='new-row')
        button = dict(self.node('new-button-path', 'Button', '添加标签', 700), parent='new-row')
        focused = {'nodes': [self.node('new-body', 'TextArea', 'Body', 100), tag, button], 'evidence': 'focused/evidence.json'}
        changed = dict(focused, nodes=[dict(n, text='TagToken') if n['key'] == 'new-tag-path' else n for n in focused['nodes']],
                       evidence='typed/evidence.json', screenshot='typed/native.png')
        runner.result, runner.task, runner.device = {'actions': []}, 'test', SimpleNamespace(count=0)
        def tap(label, choose):
            runner.result['actions'].append({'node': choose(full), 'delivered': True})
            return focused
        samples = iter((focused, changed))
        def wait(label, predicate):
            evidence = next(samples)
            self.assertTrue(predicate(evidence))
            return evidence
        runner.tap, runner.wait, runner.persist = tap, wait, lambda: None
        runner.command = lambda *args: 'No Error'
        try:
            runner.fill('tag', 'TagToken')
        except ValueError as error:
            self.fail('A structural path cannot be treated as persistent identity: ' + str(error))
        self.assertEqual(runner.result['actions'][-1]['selector'], {'key': 'new-tag-path'})
        self.assertTrue(runner.result['actions'][-1]['delivered'])

    def test_editor_observation_allows_async_content_to_arrive_and_keeps_both_snapshots(self):
        runner = driver.HarmonyRunner.__new__(driver.HarmonyRunner)
        expected = driver.FIXTURES['A']
        empty = self.editor_snapshot('', '', 'immediate/evidence.json')
        loaded = self.editor_snapshot(expected['title'], expected['body'], 'loaded/evidence.json')
        runner.result, runner.task, runner.persist = {}, 'test', lambda: None
        runner.wait = lambda *args: empty
        runner.capture = lambda label: loaded
        with patch.object(driver.time, 'sleep'), patch.object(driver.time, 'monotonic', side_effect=range(20)):
            actual, first, final = runner.observe_editor_content('reopen-A', expected)
        self.assertEqual(driver.business_check('reopen', expected, actual)['status'], 'passed')
        self.assertEqual((first['evidence'], final['evidence']), ('immediate/evidence.json', 'loaded/evidence.json'))
        self.assertEqual(runner.result['editor_loads'][0]['immediate_content'], {'title': '', 'body': ''})

    def test_persistent_readable_editor_mismatch_remains_business_failure(self):
        runner = driver.HarmonyRunner.__new__(driver.HarmonyRunner)
        wrong = self.editor_snapshot('WrongTitle', 'WrongBody', 'wrong/evidence.json')
        runner.result, runner.task, runner.persist = {}, 'test', lambda: None
        runner.wait = lambda *args: wrong
        runner.capture = lambda label: self.fail('No polling is permitted after this zero deadline')
        with patch.object(driver.time, 'monotonic', side_effect=range(20)):
            actual, _, final = runner.observe_editor_content('reopen-A', driver.FIXTURES['A'], timeout=0)
        self.assertEqual(actual, {'title': 'WrongTitle', 'body': 'WrongBody'})
        self.assertEqual(driver.business_check('reopen', driver.FIXTURES['A'], actual)['status'], 'failed')
        self.assertEqual(final['evidence'], 'wrong/evidence.json')

    @classmethod
    def editor_snapshot(cls, title, body, evidence):
        return {'nodes': [cls.node('title', 'TextInput', title, 100), cls.node('body', 'TextArea', body, 300),
                          cls.node('tag', 'TextInput', '', 800), cls.node('save', 'Button', '保存', 20)],
                'evidence': evidence}

    def test_wal_only_content_is_read_without_changing_any_collected_raw_file(self):
        with tempfile.TemporaryDirectory() as temp, closing(sqlite3.connect(Path(temp) / 'joplin.db')) as writer:
            path = Path(temp) / 'joplin.db'
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('CREATE TABLE notes(id TEXT, title TEXT, body TEXT)')
            for table in ('folders', 'note_tags', 'deleted_items'):
                writer.execute('CREATE TABLE ' + table + '(id TEXT)')
            writer.commit()
            writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            writer.execute('INSERT INTO notes VALUES (?,?,?)', ('wal1', 'OnlyInWAL', 'First\nSecond'))
            writer.commit()
            self.assertGreater((Path(temp) / 'joplin.db-wal').stat().st_size, 0)
            with closing(sqlite3.connect(path.resolve().as_uri() + '?immutable=1', uri=True)) as main_only:
                self.assertEqual(main_only.execute('SELECT COUNT(*) FROM notes').fetchone()[0], 0)
            def hashes():
                return {item.name: hashlib.sha256(item.read_bytes()).hexdigest() for item in Path(temp).iterdir() if item.is_file()}
            before = hashes()
            observed = driver.read_database(path)
            self.assertEqual(observed['status'], 'observed')
            self.assertEqual(observed['notes'], [{'id': 'wal1', 'title': 'OnlyInWAL', 'body': 'First\nSecond'}])
            self.assertEqual(hashes(), before, 'SQLite analysis must not mutate the preserved raw SHM or any other raw file')


if __name__ == '__main__':
    unittest.main()
