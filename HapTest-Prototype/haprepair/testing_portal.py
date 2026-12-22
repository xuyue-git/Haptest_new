"""Loopback-only HTTP boundary for the testing workbench."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import secrets
from urllib.parse import unquote, urlsplit, parse_qs

from .portal_jobs import MAX_ZIP, ROOT, PORTAL_SCOPE as SCOPE, PortalError, PortalJobs
from .portal_device import device_lease
from .portal_repair_loop import RepairLoops


class PortalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address=('127.0.0.1', 61880), jobs=None, state_dir=None):
        if address[0] != '127.0.0.1': raise ValueError('Only 127.0.0.1 is permitted')
        self._state_lease = None
        super().__init__(address, PortalHandler)
        state_root = Path(jobs.state_dir if jobs is not None else state_dir or ROOT / 'out/testing-portal').resolve()
        try:
            lease = device_lease(state_root / '.server.lock')
            try:
                lease.__enter__()
            except RuntimeError as error:
                raise RuntimeError('工作台数据目录已被另一服务占用，请使用已有页面或独立 --state-dir。') from error
            self._state_lease = lease
            self.jobs = jobs or PortalJobs(state_root)
            self.loops = RepairLoops(self.jobs)
        except BaseException:
            self.server_close()
            raise

    def server_close(self):
        try:
            super().server_close()
        finally:
            lease, self._state_lease = self._state_lease, None
            if lease is not None:
                lease.__exit__(None, None, None)


class PortalHandler(BaseHTTPRequestHandler):
    server_version = 'HapTestPortal/1'

    def log_message(self, format, *args):
        pass

    def reply(self, value, status=200):
        raw = json.dumps(value, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(raw)

    def picture(self, raw):
        self.send_response(200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(raw)

    def check_host(self):
        port = self.server.server_port
        if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'):
            raise PortalError('仅允许本机地址访问', 403)

    def do_GET(self):
        try:
            self.check_host()
            path = unquote(urlsplit(self.path).path)
            jobs = self.server.jobs
            if path == '/api/identity': return self.reply(dict(scope=SCOPE,csrfToken=jobs.token))
            if path == '/api/state': return self.reply(jobs.state())
            if path == '/api/repair-loop': return self.reply(self.server.loops.state(parse_qs(urlsplit(self.path).query).get('run', [None])[0]))
            if path.startswith('/repair-loop/') and path.endswith('.png') and path.count('/') == 4:
                return self.picture(self.server.loops.picture(*path.removesuffix('.png').split('/')[2:]))
            if path.startswith('/api/runs/'):
                return self.reply({'run': jobs.public_run(jobs.run(path.removeprefix('/api/runs/')))})
            if path.startswith('/downloads/'):
                token = parse_qs(urlsplit(self.path).query).get('token', [''])[0]
                if not secrets.compare_digest(token, jobs.token):
                    raise PortalError('下载令牌失效，请刷新工作台', 403)
                parts = path.strip('/').split('/')
                if len(parts) != 4 or parts[-1] != 'source.zip':
                    raise PortalError('下载不存在', 404)
                try:
                    target = jobs.source_download(parts[1], parts[2])
                except (ValueError, KeyError) as error:
                    if isinstance(error, PortalError): raise
                    raise PortalError('源码或证据校验失败，未导出文件', 409) from error
                raw = target.read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', 'application/zip')
                self.send_header('Content-Length', str(len(raw)))
                self.send_header('Content-Disposition', 'attachment; filename="haptest-source.zip"')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.end_headers(); self.wfile.write(raw)
                return
            assets = {'/': 'index.html', '/app.css': 'app.css', '/app.js': 'app.js', '/repair-loop': 'repair-loop.html',
                      '/repair-loop.css': 'repair-loop.css', '/repair-loop.js': 'repair-loop.js'}
            if path in assets: target = ROOT / 'web/testing-portal' / assets[path]
            elif path.startswith(('/artifacts/', '/history/')): target = jobs.artifact(path)
            else: raise PortalError('页面不存在', 404)
            if not target.is_file(): raise PortalError('文件不存在', 404)
            raw = target.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', (mimetypes.guess_type(str(target))[0] or 'application/octet-stream') + ('; charset=utf-8' if target.suffix in ('.html', '.css', '.js', '.json', '.txt', '.log') else ''))
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'")
            self.send_header('Cache-Control', 'no-store')
            self.end_headers(); self.wfile.write(raw)
        except PortalError as error: self.reply({'error': str(error)}, error.status)
        except (OSError, ValueError, KeyError): self.reply({'error': '无法读取本地数据'}, 400)

    def do_POST(self):
        try:
            self.check_host()
            jobs = self.server.jobs
            origin = self.headers.get('Origin')
            if origin not in (f'http://127.0.0.1:{self.server.server_port}', f'http://localhost:{self.server.server_port}'):
                raise PortalError('请求来源必须是本机工作台', 403)
            if not secrets.compare_digest(self.headers.get('X-HapTest-Token', ''), jobs.token):
                raise PortalError('请求令牌无效；请刷新工作台', 403)
            if self.headers.get('Transfer-Encoding'): raise PortalError('不支持流式编码')
            length = int(self.headers.get('Content-Length', '-1'))
            if length < 0: raise PortalError('需要 Content-Length')
            if length > MAX_ZIP: raise PortalError('请求超过 100 MB', 413)
            raw = self.rfile.read(length)
            if len(raw) != length: raise PortalError('请求内容不完整')
            path = urlsplit(self.path).path
            if path == '/api/projects':
                if self.headers.get_content_type() != 'application/zip': raise PortalError('请上传 application/zip', 415)
                return self.reply({'project': jobs.upload(raw, unquote(self.headers.get('X-Filename', 'source.zip')))}, 201)
            if len(raw) > 4 * 1024 * 1024: raise PortalError('JSON 回复过大', 413)
            payload = json.loads(raw or b'{}')
            if not isinstance(payload, dict): raise PortalError('需要 JSON 对象')
            if path == '/api/model/settings': return self.reply({'model': jobs.configure_model(payload)})
            if path == '/api/model/check': return self.reply(jobs.check_model())
            if path == '/api/local-model/settings': return self.reply({'localModel': jobs.configure_local_model(payload)})
            if path == '/api/local-model/check': return self.reply(jobs.check_local_model())
            if path == '/api/repair-loop/detect': return self.reply(self.server.loops.detect(), 201)
            if path == '/api/repair-loop/approve': return self.reply(self.server.loops.approve(payload.get('run'), payload.get('firstBodySHA256'), payload.get('maxRequests')), 201)
            if path == '/api/repair-loop/hold': return self.reply(self.server.loops.hold(payload.get('run'), payload.get('on')))
            if path == '/api/projects/sample': return self.reply({'project': jobs.sample()}, 201)
            if path == '/api/runs':
                options = dict(test_mode=payload.get('testMode','phone'))
                if 'executionMode' in payload:
                    options['execution_mode'] = payload['executionMode']
                return self.reply({'run': jobs.start(payload.get('projectId'), **options)}, 201)
            parts = path.strip('/').split('/')
            if len(parts) == 4 and parts[:2] == ['api', 'runs']:
                if parts[3] == 'visual-review': return self.reply({'run': jobs.request_visual(parts[2], payload.get('reportSha256'), payload.get('checkpointId'))})
                if parts[3] == 'approve':
                    options = {'visual':payload['visual']} if 'visual' in payload else {}
                    if 'sourceRanges' in payload:
                        if not isinstance(payload['sourceRanges'], dict) or not payload['sourceRanges']:
                            raise PortalError('源码范围需要非空文件与行号映射')
                        options['source_ranges'] = payload['sourceRanges']
                    return self.reply({'run': jobs.approve(parts[2], payload.get('reportSha256'), **options)})
                if parts[3] == 'confirm-visual-fix':
                    return self.reply({'run': jobs.confirm_visual_fix(parts[2], payload.get('reportSha256'), payload.get('reviewId'))})
                if parts[3] == 'response': return self.reply({'run': jobs.response(parts[2], payload)}, 201)
                if parts[3] == 'retry-model': return self.reply({'run': jobs.retry_model(parts[2], payload.get('reportSha256'))})
            raise PortalError('接口不存在', 404)
        except PortalError as error: self.reply({'error': str(error)}, error.status)
        except (ValueError, KeyError, UnicodeError): self.reply({'error': '请求 JSON 或长度无效'}, 400)
        except OSError: self.reply({'error': '本地文件操作失败；请检查路径和权限'}, 400)


def create_server(port=61880, state_dir=None):
    return PortalServer(('127.0.0.1', port), state_dir=state_dir)
