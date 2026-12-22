"""Workbench side of the layout repair loop: detect once, approve once, then one worker process runs to the end.

The worker is separate from the web service, so closing the page or the service does not stop a device test half way.
The API key goes to the worker through its standard input and is never written to a file, an argument or the environment.
"""
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from PIL import Image

from .evidence import timestamp
from .layout_consistency import ROLES
from .portal_device import device_lease
from .portal_jobs import ROOT, PortalError

RUNS = ROOT/'out/layout-repair-loop'
SCRIPT = ROOT/'scripts/layout_repair_run.py'
NAME = re.compile(r'[a-z0-9]{4,16}')
PROVIDER = 'deepseek-relay'


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8')) if Path(path).is_file() else None


class RepairLoops:
    def __init__(self, jobs, runs=RUNS):
        self.jobs, self.runs, self.started = jobs, Path(runs), {}

    def folder(self, run):
        if not isinstance(run, str) or not NAME.fullmatch(run) or not (self.runs/run).is_dir():
            raise PortalError('没有这次记录', 404)
        return self.runs/run

    def running(self, folder):
        worker = self.started.get(folder.name)                            # just started, has not taken its lock yet
        if worker is not None and worker.poll() is None:
            return True
        try:
            with device_lease(folder/'.worker.lock'):
                return False
        except RuntimeError:
            return True

    def all(self):
        return sorted((p for p in self.runs.glob('*') if p.is_dir() and NAME.fullmatch(p.name)), key=lambda p: p.stat().st_ctime, reverse=True)

    def state(self, run=None):
        folders = self.all()
        local = self.jobs.local_model.public()
        result = dict(csrfToken=self.jobs.token, keyReady=local.get('provider') == PROVIDER and local.get('configured') is True,
                      runs=[p.name for p in folders], run=None)
        if run or folders:
            result['run'] = self.summary(self.folder(run) if run else folders[0])
        return result

    def summary(self, folder):
        progress = folder/'progress.jsonl'
        lines = [json.loads(line) for line in progress.read_text(encoding='utf-8').splitlines()] if progress.is_file() else []
        requests = [_read(p) for p in sorted(folder.glob('request-[0-9].json'))]
        rounds = []
        for number in range(4):
            proposal, package, check = (_read(folder/f'{name}-{number}.json') for name in ('proposal', 'package', 'check'))
            if proposal or package:
                rounds.append(dict(number=number, usable=proposal and proposal['usable'], reason=proposal and proposal.get('reason'),
                                   edits=[dict(old=e['old'], new=e['new']) for e in (proposal or {}).get('edits', [])],
                                   built=package and package['ok'], problems=check, pictures=[r for r in ROLES if self.picture_path(folder, number, r)]))
        baseline = _read(folder/'baseline.json')
        return dict(id=folder.name, plan=_read(folder/'plan.json'), firstRequest=_read(folder/'first-request.json'), approval=_read(folder/'approval.json'),
                    found=baseline and baseline['report'], progress=lines[-30:], rounds=rounds, requests=len(requests),
                    rehearsal=any('replay' in r for r in requests), outcome=_read(folder/'outcome.json'), stopped=_read(folder/'stopped.json'),
                    hold=(folder/'hold').exists(), running=self.running(folder))

    @staticmethod
    def picture_path(folder, number, role):
        found = sorted(folder.glob(f'native-walk-{number}-{role}-*/observations/*-page-editor/native.png'), key=lambda p: p.stat().st_mtime)
        return found[-1] if found else None

    def picture(self, run, number, role):
        path = self.picture_path(self.folder(run), int(number), role) if re.fullmatch('[0-3]', number) and role in ROLES else None
        if path is None:
            raise PortalError('没有这张截图', 404)
        with Image.open(path) as opened:                                  # recorded upside down by the emulator
            image = opened.convert('RGB').transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        image = image.crop((0, 0, image.width, image.height//2))
        image.thumbnail((1100, 1100))
        raw = io.BytesIO()
        image.save(raw, 'PNG')
        return raw.getvalue()

    def spawn(self, command, folder, key=''):
        with self.jobs.lock:
            if self.jobs.active() or any(self.running(p) for p in self.all()):
                raise PortalError('已有任务在运行，结束后再开始', 409)
            with (self.runs/(folder.name+'.log')).open('ab') as log:
                worker = subprocess.Popen([sys.executable, '-B', '-X', 'utf8', '-m', 'haprepair.portal_repair_loop', command, folder.name], cwd=ROOT,
                                          stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            worker.stdin.write(key.encode()+b'\n')
            worker.stdin.close()
            self.started[folder.name] = worker

    def detect(self):
        name = datetime.now().strftime('w%m%d%H%M%S')
        (self.runs/name).mkdir(parents=True)
        self.spawn('detect', self.runs/name)
        return dict(id=name)

    def approve(self, run, first_body, requests):
        """The click that shows the request, its limits and the number of paid requests. The same click continues a stopped run."""
        folder = self.folder(run)
        plan, approval = _read(folder/'plan.json'), _read(folder/'approval.json')
        if plan is None or (folder/'outcome.json').is_file():
            raise PortalError('检测还没有完成，或这次已经结束', 409)
        if any('replay' in (_read(p) or {}) for p in folder.glob('request-[0-9].json')):
            raise PortalError('这是离线演练的记录，不能发送付费请求', 409)
        if first_body != plan['firstBodySHA256'] or type(requests) is not int or not 1 <= requests <= plan['maxRequests']:
            raise PortalError('批准内容与页面显示的请求不符', 409)
        client = self.jobs.local_model
        if client.public().get('provider') != PROVIDER or not client.public()['configured']:
            raise PortalError('请先填写 DeepSeek 中转的 API Key', 409)
        if approval and approval['maxRequests'] != requests:
            raise PortalError('这次已经批准过，继续运行时次数不能更改', 409)
        if not approval:
            value = dict({k: plan[k] for k in ('endpoint', 'model', 'maxOutputTokens', 'firstBodySHA256')}, authorized=True, maxRequests=requests,
                         approvedAt=timestamp(), how='工作台页面点击批准')
            with (folder/'approval.json').open('x', encoding='utf-8') as stream:
                json.dump(value, stream, ensure_ascii=False, indent=1)
        with client._lock:
            key = client._api_key
        self.spawn('run', folder, key)
        return self.summary(folder)

    def hold(self, run, on):
        folder = self.folder(run)
        if on is True:
            (folder/'hold').touch()
        else:
            (folder/'hold').unlink(missing_ok=True)
        return self.summary(folder)


def worker(command, run):
    sys.path.insert(0, str(SCRIPT.parent))
    import layout_repair_run
    if os.name == 'nt':                                                   # keep Windows awake while this process lives, no setting is changed
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    layout_repair_run.main(command, run)


if __name__ == '__main__':
    os.chdir(ROOT)
    worker(*sys.argv[1:])
