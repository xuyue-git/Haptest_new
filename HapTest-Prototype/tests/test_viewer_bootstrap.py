import os
from pathlib import Path
import subprocess
import tempfile
import unittest


@unittest.skipUnless(os.name == 'nt', 'Windows viewer launcher')
class ViewerBootstrapTests(unittest.TestCase):
    def test_agent_upload_uses_existing_ascii_path(self):
        launcher = Path(__file__).resolve().parents[1]/'Start-HapTestViewer.ps1'
        with tempfile.TemporaryDirectory(prefix='haptest-viewer-') as folder:
            root = Path(folder)
            sent_path = root/'sent-path.txt'
            (root/'hdc.ps1').write_text('''
if ($args[2] -eq 'shell' -and $args[3] -eq 'ls') {
    if (Test-Path -LiteralPath $env:HAPTEST_FAKE_SENT_PATH) { '/data/local/tmp/agent.so' }
    else { 'No such file' }
    exit 0
}
if ($args[2] -eq 'shell' -and $args[3] -eq 'file') { 'x86-64'; exit 0 }
if ($args[2] -eq 'file' -and $args[3] -eq 'send') {
    Set-Content -LiteralPath $env:HAPTEST_FAKE_SENT_PATH -Value $args[4]
    if ($args[4] -match '[^\\x00-\\x7f]') { '[Fail]Error opening file'; exit 0 }
    'FileTransfer finish'; exit 0
}
throw ('Unexpected HDC command: ' + ($args -join ' '))
''', encoding='utf-8')
            (root/'node.cmd').write_text('@echo off\r\nexit /b 0\r\n', encoding='ascii')
            env = os.environ.copy()
            env['HAPTEST_FAKE_SENT_PATH'] = str(sent_path)
            result = subprocess.run(
                ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(launcher),
                 '-Hdc', str(root/'hdc.ps1'), '-Target', 'fixture', '-Output', str(root/'output')],
                env=env, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            agent = Path(sent_path.read_text(encoding='utf-8-sig').strip())
            self.assertTrue(agent.is_absolute())
            self.assertTrue(agent.is_file())
            self.assertTrue(str(agent).isascii())
