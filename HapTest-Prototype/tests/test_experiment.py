import importlib.util
import tempfile
from pathlib import Path
import unittest

from haprepair.evidence import read_json, write_json


class ExperimentTests(unittest.TestCase):
    def test_cases_are_isolated_and_model_cannot_change_html_in_css_experiment(self):
        self.assertIsNotNone(importlib.util.find_spec('haprepair.experiment'), 'Experiment runner is missing')
        from haprepair.experiment import prepare_case, validate_proposal
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template = root / 'template'
            template.mkdir()
            (template / 'index.html').write_text('<button id="save">Save</button>', encoding='utf-8')
            (template / 'style.css').write_text('width:600px; color:red;', encoding='utf-8')
            config = {'files': ['index.html', 'style.css'], 'editable_files': ['style.css'], 'strip_comments': False}
            case = {'id': 'narrow', 'setup_edits': [{'path': 'style.css', 'old': 'color:red;', 'new': 'color:blue;'}]}
            source = prepare_case(template, config, case, root / 'trial')
            self.assertIn('color:red', (template / 'style.css').read_text())
            self.assertIn('color:blue', (source / 'style.css').read_text())
            with self.assertRaises(ValueError):
                validate_proposal(source, [{'path': 'index.html', 'old': 'Save', 'new': 'Hidden'}], config)
            patch = validate_proposal(source, [{'path': 'style.css', 'old': '600px', 'new': '100%'}], config)
            self.assertEqual(patch['files'][0]['path'], 'style.css')

    def test_summary_counts_failed_trials_and_does_not_claim_missing_data_success(self):
        self.assertIsNotNone(importlib.util.find_spec('haprepair.experiment'))
        from haprepair.experiment import summarize
        trials = [{'case': 'a', 'mode': 'source-only', 'outcome': 'pass', 'elapsed_seconds': 2,
                   'model_usage': {'prompt_tokens': 10, 'completion_tokens': 5}},
                  {'case': 'a', 'mode': 'source-and-evidence', 'outcome': 'invalid-patch', 'elapsed_seconds': 3,
                   'model_usage': None}]
        result = summarize(trials)
        self.assertEqual(result['source-only']['passed'], 1)
        self.assertEqual(result['source-and-evidence']['passed'], 0)
        self.assertEqual(result['source-and-evidence']['total'], 1)
        self.assertEqual(result['source-and-evidence']['tokens'], None)


if __name__ == '__main__':
    unittest.main()
