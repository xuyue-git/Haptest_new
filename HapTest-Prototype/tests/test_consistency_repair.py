import unittest
import tempfile
from pathlib import Path
from haprepair.pipeline import tree_hashes
from haprepair.repair import digest
from scripts.consistency_repair import comparable_retest, candidate_matches_retest


class RepairAcceptanceTests(unittest.TestCase):
    def test_changed_test_or_missing_check_cannot_close_loop(self):
        baseline = {'test_hashes': {'test.py': 'original'}, 'tests_unchanged': True, 'source_unchanged': True}
        after = {**baseline, 'verdict': 'passed', 'profiles': ['phone', 'tablet', 'desktop'],
                 'runs': [{'profile': p, 'checks': [{'id': 'create', 'passed': True, 'semantic': 'saved note'}]}
                          for p in ['phone', 'tablet', 'desktop']]}
        self.assertTrue(comparable_retest(baseline, after, ('create',))['accepted'])
        after['test_hashes'] = {'test.py': 'weakened'}
        self.assertFalse(comparable_retest(baseline, after, ('create',))['accepted'])
        after['test_hashes'] = baseline['test_hashes']
        after['runs'][1]['checks'] = []
        self.assertFalse(comparable_retest(baseline, after, ('create',))['accepted'])

    def test_source_or_build_modified_after_retest_cannot_be_delivered(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / 'Note.vue').write_text('tested source')
            (source / 'client/dist').mkdir(parents=True)
            (source / 'client/dist/app.js').write_text('tested build')
            patch = {'files': [{'path': 'Note.vue', 'after_sha256': digest((source / 'Note.vue').read_bytes())}]}
            after = {'started_source_hashes': {'Note.vue': patch['files'][0]['after_sha256']},
                     'frontend_assets': tree_hashes(source / 'client/dist')}
            self.assertTrue(all(candidate_matches_retest(source, after, patch).values()))
            (source / 'Note.vue').write_text('untested change')
            self.assertFalse(all(candidate_matches_retest(source, after, patch).values()))
            (source / 'Note.vue').write_text('tested source')
            (source / 'client/dist/app.js').write_text('untested build')
            self.assertFalse(all(candidate_matches_retest(source, after, patch).values()))
