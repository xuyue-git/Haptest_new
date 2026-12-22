import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name == 'nt' and shutil.which('pwsh.exe'), 'PowerShell 7 research forwarding')
class ResearchForwardTests(unittest.TestCase):
    def invoke(self, root, mode):
        (root/'mode').write_text(mode)
        (root/'fake.py').write_text('''import sys,time
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
with (root/'calls').open('a') as log: log.write(str(time.monotonic()) + ' ' + ' '.join(args) + '\\n')
mode = (root/'mode').read_text()
if args[-2:] == ['fport', 'ls']:
    if mode == 'existing' or (root/'created').exists():
        print('fixture-device    tcp:8080 tcp:8080    [Reverse]')
elif mode == 'failure':
    print('[Fail]TCP Port listen failed at 8080')
else:
    (root/'created').touch()
    print('Forwardport result:OK')
''', encoding='utf-8')
        tool = root/'fake.cmd'
        tool.write_text(f'@"{sys.executable}" "{root / "fake.py"}" %*\n', encoding='utf-8')
        launcher = Path(__file__).resolve().parents[1]/'scripts/ensure-research-forward.ps1'
        try:
            result = subprocess.run(['pwsh.exe', '-NoProfile', '-File', str(launcher),
                                     '-Hdc', str(tool), '-Target', 'fixture-device'],
                                    capture_output=True, text=True, errors='replace', timeout=15)
        except subprocess.TimeoutExpired as error:
            calls = (root/'calls').read_text() if (root/'calls').exists() else '(fake HDC not reached)'
            error.add_note('Fake HDC phase timestamps before timeout:\n' + calls)
            raise
        return result, (root/'calls').read_text() if (root/'calls').exists() else ''

    def test_timeout_preserves_last_fake_hdc_stage_without_relaxing_budget(self):
        with tempfile.TemporaryDirectory(prefix='haprepair-forward-') as folder:
            root=Path(folder);(root/'calls').write_text('1.0 -t fixture-device fport ls\n')
            error=subprocess.TimeoutExpired('fixture',15)
            with patch('tests.test_research_forward.subprocess.run',side_effect=error) as run:
                with self.assertRaises(subprocess.TimeoutExpired) as caught:self.invoke(root,'missing')
            self.assertIn('fport ls',caught.exception.__notes__[0])
            self.assertEqual(run.call_args.kwargs['timeout'],15)

    def test_existing_exact_reverse_mapping_is_reused(self):
        with tempfile.TemporaryDirectory(prefix='haprepair-forward-') as folder:
            result, calls = self.invoke(Path(folder), 'existing')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('RESEARCH_FORWARD_READY', result.stdout)
            self.assertNotIn(' rport ', calls)

    def test_missing_mapping_is_created_and_verified(self):
        with tempfile.TemporaryDirectory(prefix='haprepair-forward-') as folder:
            result, calls = self.invoke(Path(folder), 'missing')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('RESEARCH_FORWARD_READY', result.stdout)
            self.assertEqual(calls.count('fport ls'), 2)
            self.assertEqual(calls.count('rport tcp:8080 tcp:8080'), 1)

    def test_zero_exit_failure_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix='haprepair-forward-') as folder:
            result, _ = self.invoke(Path(folder), 'failure')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Research forwarding failed', result.stderr)
