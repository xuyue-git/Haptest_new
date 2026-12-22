import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/consistency_flatnotes.py'
if SCRIPT.exists():
    spec = importlib.util.spec_from_file_location('consistency_flatnotes', SCRIPT)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
else:
    driver = None


class RealDataOracleTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(driver, 'Application driver is not implemented')

    def test_ui_or_api_success_without_file_cannot_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            result = driver.verify_note(Path(folder), 'Example', {'title': 'Example', 'content': 'expected'}, 'expected')
            self.assertFalse(result['matches'])

    def test_actual_api_and_disk_content_both_must_match(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'Example.md').write_text('wrong', encoding='utf-8')
            result = driver.verify_note(root, 'Example', {'title': 'Example', 'content': 'expected'}, 'expected')
            self.assertFalse(result['matches'])
            (root / 'Example.md').write_text('expected', encoding='utf-8')
            self.assertTrue(driver.verify_note(root, 'Example', {'title': 'Example', 'content': 'expected'}, 'expected')['matches'])

    def test_observation_cannot_read_outside_run_data(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                driver.verify_note(Path(folder), '../other', {'title': '../other'}, '')

    def test_ui_full_content_must_match_not_just_keyword(self):
        self.assertTrue(hasattr(driver, 'verify_ui'), 'Complete visible UI oracle is missing')
        expected = '## Heading\n\nkeyword 中文 😀'
        self.assertFalse(driver.verify_ui({'title': 'Example', 'text': 'Heading keyword',
                                          'mode': 'view', 'headings': [{'level': 2, 'text': 'Heading'}]}, 'Example', expected))
        self.assertTrue(driver.verify_ui({'title': 'Example', 'text': 'Heading keyword 中文 😀',
                                         'mode': 'view', 'headings': [{'level': 2, 'text': 'Heading'}]}, 'Example', expected))

    def test_changed_or_missing_frozen_test_is_rejected(self):
        self.assertTrue(hasattr(driver, 'verify_test_files'), 'Test freeze verification is missing')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            file = root / 'test.py'
            file.write_bytes(b'first')
            expected = {'test.py': driver.digest(b'first')}
            self.assertTrue(driver.verify_test_files(root, expected))
            file.write_bytes(b'second')
            self.assertFalse(driver.verify_test_files(root, expected))


if __name__ == '__main__':
    unittest.main()
