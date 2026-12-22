import json
import os
from pathlib import Path
import socket
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == 'nt' and shutil.which('pwsh.exe'), 'PowerShell 7 research backend')
class BackendLauncherTests(unittest.TestCase):
    def test_unicode_source_jar_is_launched_from_verified_ascii_runtime_copy(self):
        import hashlib
        import zipfile
        from haprepair.devices import run_command
        java_home=Path('C:/Program Files/Huawei/DevEco Studio/jbr')
        if not (java_home/'bin/javac.exe').exists():self.skipTest('Research JDK required')
        with tempfile.TemporaryDirectory(prefix='haprepair-java-path-') as folder:
            root=Path(folder)
            source=root/'research-\u7814\u7a76'
            (source/'src/main/resources/static').mkdir(parents=True)
            html=b'<html>isolated fixture</html>'
            (source/'src/main/resources/static/index.html').write_bytes(html)
            (root/'Fixture.java').write_text('''import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
public class Fixture {
 public static void main(String[] args) throws Exception {
  int port=Integer.parseInt(args[0].split("=")[1]);
  HttpServer server=HttpServer.create(new InetSocketAddress("127.0.0.1",port),0);
  server.createContext("/api/health",e->{byte[] b="ok".getBytes();e.getResponseHeaders().set("Content-Type","text/plain; charset=UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});
  server.createContext("/",e->{byte[] b="<html>isolated fixture</html>".getBytes();e.getResponseHeaders().set("Content-Type","text/html; charset=UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});
  server.start();
 }
}''',encoding='utf-8')
            subprocess.run([str(java_home/'bin/javac.exe'),'Fixture.java'],cwd=root,check=True,capture_output=True)
            with zipfile.ZipFile(root/'fixture.jar','w',zipfile.ZIP_DEFLATED) as jar:
                jar.writestr('META-INF/MANIFEST.MF','Manifest-Version: 1.0\r\nMain-Class: Fixture\r\n\r\n')
                jar.write(root/'Fixture.class','Fixture.class')
            original=source/'backend.jar'
            original.write_bytes((root/'fixture.jar').read_bytes())
            expected=hashlib.sha256(original.read_bytes()).hexdigest()
            runtime=root/'runtime'
            with socket.socket() as listener:
                listener.bind(('127.0.0.1',0));port=listener.getsockname()[1]
            launcher=Path(__file__).resolve().parents[1]/'scripts/research-backend.ps1'
            common=['pwsh.exe','-NoProfile','-File',str(launcher),'-Runtime',str(runtime)]
            try:
                run_command(common+['-Action','Start','-Source',str(source),'-Artifact',str(original),'-Port',str(port)],
                            root,root/'launcher-start.json',60)
                marker=json.loads((runtime/'process.json').read_text(encoding='utf-8-sig'))
                self.assertTrue(marker['artifact'].isascii())
                self.assertEqual(marker['source_artifact'],str(original))
                self.assertEqual(marker['artifact_sha256'].lower(),expected)
                self.assertEqual(hashlib.sha256(Path(marker['artifact']).read_bytes()).hexdigest(),expected)
                self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(),expected)
            finally:
                stopped=subprocess.run(common+['-Action','Stop'],capture_output=True,text=True,timeout=30)
                self.assertEqual(stopped.returncode,0,stopped.stdout+stopped.stderr)

    def run_launcher(self, root, port, action='Start'):
        launcher = Path(__file__).resolve().parents[1]/'scripts/research-backend.ps1'
        (root/'backend.jar').write_bytes(b'fixture artifact')
        return subprocess.run(['pwsh.exe', '-NoProfile', '-File', str(launcher),
                               '-Action', action, '-Source', str(root),
                               '-Artifact', str(root/'backend.jar'), '-Runtime', str(root/'runtime'),
                               '-Port', str(port)], capture_output=True, text=True, errors='replace', timeout=30)

    def test_unmanaged_listener_is_never_stopped(self):
        with tempfile.TemporaryDirectory(prefix='haprepair-backend-') as folder, socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            result = self.run_launcher(Path(folder), listener.getsockname()[1])
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('unmanaged process', result.stdout + result.stderr)
            with socket.create_connection(listener.getsockname(), timeout=2):
                pass

    def test_reused_pid_marker_does_not_stop_other_process(self):
        with tempfile.TemporaryDirectory(prefix='haprepair-backend-') as folder:
            root = Path(folder)
            (root/'runtime').mkdir()
            (root/'runtime/process.json').write_text(json.dumps({
                'pid': os.getpid(), 'created_at': 'wrong-start-time',
                'executable': 'java.exe', 'artifact': str(root/'backend.jar')}), encoding='utf-8')
            result = self.run_launcher(root, 7788)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Process ownership mismatch', result.stdout + result.stderr)

    def test_stale_integer_pid_marker_can_be_removed(self):
        with tempfile.TemporaryDirectory(prefix='haprepair-backend-') as folder:
            root = Path(folder)
            (root/'runtime').mkdir()
            (root/'runtime/process.json').write_text(json.dumps({'pid': 2147483647}), encoding='utf-8')
            result = self.run_launcher(root, 7788, action='Stop')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((root/'runtime/process.json').exists())

    def test_owned_process_marker_stops_only_matching_process(self):
        with tempfile.TemporaryDirectory(prefix='haprepair-backend-') as folder:
            root = Path(folder)
            (root/'runtime').mkdir()
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', str(root/'backend.jar')],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                query = (f'$p = Get-CimInstance Win32_Process -Filter "ProcessId={child.pid}"; '
                         '@{pid=$p.ProcessId;created_at=$p.CreationDate.ToUniversalTime().ToString("o");'
                         'executable=$p.ExecutablePath} | ConvertTo-Json')
                identity = json.loads(subprocess.check_output(['pwsh.exe', '-NoProfile', '-Command', query], text=True))
                identity['artifact'] = str(root/'backend.jar')
                (root/'runtime/process.json').write_text(json.dumps(identity), encoding='utf-8')
                result = self.run_launcher(root, 7788, action='Stop')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                child.wait(timeout=5)
                self.assertFalse((root/'runtime/process.json').exists())
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=5)
