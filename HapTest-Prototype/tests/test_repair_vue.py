import tempfile
import unittest
from pathlib import Path

from haprepair.repair import apply_patchset, build_prompt, make_patch


class VueRepairTests(unittest.TestCase):
    def test_vue_report_handoff_and_hash_checked_patch_preserve_crlf(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'Note.vue'
            original = b'<script>\r\nfunction close() {\r\n  discard();\r\n}\r\n</script>\r\n'
            path.write_bytes(original)
            report = {'targets': {'phone': {'analysis': {'error': 'pending timer'}}}}
            prompt = build_prompt(root, ['Note.vue'], report, 'source-and-evidence')
            patch = make_patch(root, [{'path': 'Note.vue', 'old': '  discard();',
                                       'new': '  cancelTimer();\r\n  discard();'}], 'attended-codex')
            self.assertEqual(prompt['source_hashes']['Note.vue'], patch['files'][0]['before_sha256'])
            apply_patchset(root, patch)
            self.assertEqual(path.read_bytes(), original.replace(b'  discard();', b'  cancelTimer();\r\n  discard();'))
            with self.assertRaisesRegex(ValueError, 'Source changed'):
                apply_patchset(root, patch)
