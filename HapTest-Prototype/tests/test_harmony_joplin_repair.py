"""A green retest alone is insufficient evidence for accepting a native patch."""
import importlib.util
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/harmony_joplin_repair.py'
driver = None
if SCRIPT.is_file():
    spec = importlib.util.spec_from_file_location('harmony_joplin_repair', SCRIPT)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)


class RepairAcceptanceGuards(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(driver, 'Native repair acceptance is missing')
        self.key = driver.EDITABLE[1]
        self.patch = {'files': [{'path': self.key, 'before_sha256': 'old', 'after_sha256': 'new'}]}
        self.before = {'test_hashes': {'runner': 'frozen'}, 'source_hashes': {self.key: 'old'},
                       'actions': [{'delivered': True}],
                       'tests_unchanged': True, 'source_unchanged': True,
                       'checks': [{'id': task, 'passed': task != 'N04-search-return-freshness',
                                   'expected': {'ok': True}, 'actual': {'ok': task != 'N04-search-return-freshness'},
                                   'status': 'failed' if task == 'N04-search-return-freshness' else 'passed'}
                                  for task in driver.TASKS]}
        self.after = dict(self.before, source_hashes={self.key: 'new'}, hap_sha256='new-hap',
                          actions=[{'delivered': True}], checks=[{'id': task, 'passed': True, 'status': 'passed',
                                                                 'expected': {'ok': True}, 'actual': {'ok': True}}
                                                               for task in driver.TASKS])
        self.build = {'source_hashes': {self.key: 'new'}, 'hap_sha256': 'new-hap'}

    def accepted(self, original=None, candidate=None, current_hap='new-hap'):
        return driver.acceptance(self.before, self.after,
                                 original or {self.key: 'old'}, candidate or {self.key: 'new'},
                                 self.build, current_hap, patch=self.patch)['accepted']

    def test_matching_actual_retest_can_be_accepted(self):
        self.assertTrue(self.accepted())

    def test_no_checks_or_no_native_actions_cannot_pass(self):
        self.after['actions'] = []
        self.assertFalse(self.accepted())
        self.after['actions'] = [{'delivered': True}]
        self.after['checks'] = []
        self.assertFalse(self.accepted())

    def test_source_edited_after_retest_is_rejected(self):
        self.assertFalse(self.accepted(candidate={self.key: 'unretested bytes'}))

    def test_undeclared_source_change_is_rejected_even_if_retested(self):
        changed = {self.key: 'new', 'entry/src/main/ets/core/services/Repositories.ets': 'undeclared'}
        self.after['source_hashes'] = changed
        self.build['source_hashes'] = changed
        self.assertFalse(self.accepted(candidate=changed))

    def test_empty_observations_and_undelivered_actions_cannot_pass(self):
        self.after['actions'] = [{'delivered': False}]
        self.assertFalse(self.accepted())
        self.after['actions'] = [{'delivered': True}]
        self.after['checks'][0].update(expected={}, actual=None)
        self.assertFalse(self.accepted())

    def test_current_hap_must_be_the_built_and_retested_hap(self):
        self.assertFalse(self.accepted(current_hap='different-hap'))
        self.build['source_hashes'] = {self.key: 'unbuilt'}
        self.assertFalse(self.accepted())

    def test_different_tests_or_original_changes_are_rejected(self):
        self.assertFalse(self.accepted(original={self.key: 'changed original'}))
        self.after['test_hashes'] = {'runner': 'changed'}
        self.assertFalse(self.accepted())

    def test_harness_error_baseline_is_not_an_application_defect(self):
        self.before['checks'][0] = {'id': driver.TASKS[0], 'passed': None, 'status': 'error'}
        self.assertFalse(self.accepted())

    def test_prepare_rejects_missing_observations_and_changed_source_flag(self):
        for invalid in ('missing-data', 'changed-source', 'no-actions'):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as temp:
                base = Path(temp)
                source = base / 'original'
                source.mkdir()
                for name in driver.EDITABLE:
                    path = source / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('// original\n', encoding='utf-8')
                report = dict(self.before, source=str(source), actions=[{'delivered': True}],
                              source_hashes=driver.tree_hashes(source, driver.IGNORED_SOURCE_NAMES),
                              test_hashes={'tests/test_harmony_joplin_repair.py': driver.digest(SCRIPT.parents[1].joinpath(
                                  'tests/test_harmony_joplin_repair.py').read_bytes())})
                if invalid == 'missing-data':
                    report['checks'] = [dict(c, expected={}, actual=None) for c in self.before['checks']]
                elif invalid == 'changed-source':
                    report['source_unchanged'] = False
                else:
                    report['actions'] = []
                path = base / 'report.json'
                path.write_text(json.dumps(report), encoding='utf-8')
                with self.assertRaises(ValueError), redirect_stdout(io.StringIO()):
                    driver.prepare(path, base / 'repair', base / 'candidate')
                self.assertFalse((base / 'repair').exists())

    def test_native_evidence_files_and_acknowledged_commands_are_required(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            frame = {'nodes': [{'type': 'Button'}], 'bundle': 'cn.lancenas.joplinhap', 'foreground_verified': True}
            for name in ('before.json', 'after.json'):
                (root / name).write_text(json.dumps(frame), encoding='utf-8')
            command = ['shell', 'uitest', 'uiInput', 'click', '100', '200']
            (root / 'command.json').write_text(json.dumps({'argv': ['hdc.exe', '-t', '127.0.0.1:15557', *command],
                                                          'stdout': 'No Error', 'returncode': 0}), encoding='utf-8')
            report = {'actions': [{'delivered': True, 'before': 'before.json', 'after': 'after.json',
                                   'argv': command, 'command_log': 'command.json'}]}
            self.assertTrue(driver.evidence_files_present(report, root))
            (root / 'command.json').unlink()
            self.assertFalse(driver.evidence_files_present(report, root))
            report['actions'][0]['before'] = '../outside.json'
            self.assertFalse(driver.evidence_files_present(report, root))

    def test_actual_accept_rejects_an_extra_edit_before_build_and_retest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, candidate, output = root / 'original', root / 'candidate', root / 'repair'
            output.mkdir()
            for name in (self.key, 'entry/src/main/ets/core/services/Repositories.ets'):
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('// old\n', encoding='utf-8')
            original_hashes = driver.tree_hashes(source, driver.IGNORED_SOURCE_NAMES)
            shutil.copytree(source, candidate)
            (candidate / self.key).write_text('// declared patch\n', encoding='utf-8')
            (candidate / 'entry/src/main/ets/core/services/Repositories.ets').write_text('// undeclared\n', encoding='utf-8')
            current = driver.tree_hashes(candidate, driver.IGNORED_SOURCE_NAMES)
            hap = output / 'entry.hap'
            hap.write_bytes(b'offline test artifact')
            before = dict(self.before, source=str(source), source_hashes=original_hashes,
                          test_hashes={'tests/test_harmony_joplin_repair.py': driver.digest(
                              SCRIPT.parents[1].joinpath('tests/test_harmony_joplin_repair.py').read_bytes())})
            after = dict(self.after, source=str(candidate), source_hashes=current,
                         test_hashes=before['test_hashes'], hap_sha256=driver.digest(hap.read_bytes()))
            command = ['shell', 'uitest', 'uiInput', 'click', '100', '200']
            for folder, report in ((root / 'baseline', before), (root / 'retest', after)):
                folder.mkdir()
                for name in ('before.json', 'after.json'):
                    driver.write_json(folder / name, {'nodes': [{'type': 'Button'}],
                        'bundle': 'cn.lancenas.joplinhap', 'foreground_verified': True})
                driver.write_json(folder / 'command.json', {'argv': ['hdc.exe', '-t', '127.0.0.1:15557', *command],
                                                          'stdout': 'No Error', 'returncode': 0})
                report['actions'] = [{'delivered': True, 'before': 'before.json', 'after': 'after.json',
                                      'argv': command, 'command_log': 'command.json'}]
                driver.write_json(folder / 'report.json', report)
            baseline_path, retest_path = root / 'baseline/report.json', root / 'retest/report.json'
            driver.write_json(output / 'baseline.json', before)
            driver.write_json(output / 'model-handoff.json', {'original': str(source), 'candidate': str(candidate),
                'baseline_report': str(baseline_path), 'baseline_report_sha256': driver.digest(baseline_path.read_bytes())})
            driver.write_json(output / 'build.json', {'hap': str(hap), 'hap_sha256': after['hap_sha256'], 'source_hashes': current})
            driver.write_json(output / 'patch.json', {'files': [{'path': self.key,
                'before_sha256': original_hashes[self.key], 'after_sha256': current[self.key]}]})
            with self.assertRaises(SystemExit) as stopped, redirect_stdout(io.StringIO()):
                driver.accept(output, retest_path)
            self.assertEqual(stopped.exception.code, 2)
            result = driver.read(output / 'acceptance.json')
            self.assertFalse(result['accepted'])
            self.assertFalse(result['guards']['candidate_only_contains_exported_patch'])
            self.assertTrue(all(value for name, value in result['guards'].items()
                                if name != 'candidate_only_contains_exported_patch'))


if __name__ == '__main__':
    unittest.main()
