"""Local, persistent orchestration around the frozen native testing tools."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import uuid
import zipfile
from datetime import datetime, timezone

from .pipeline import IGNORED_SOURCE_NAMES, copy_source, tree_hashes
from .portal_model import ModelAPIError, PortalModel
from . import portal_three, portal_consistency, portal_application

ROOT = Path(__file__).resolve().parents[1]
MAX_ZIP = 100 * 1024 * 1024
MAX_EXPANDED = 200 * 1024 * 1024
SCOPE = '固定 HarmonyOS API21 手机的八项 Joplin 业务任务；平板、桌面和完整图形效果未验证。截图为设备原始 flipY 证据。'
PORTAL_SCOPE = portal_consistency.SCOPE


class PortalError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    """Publish a complete JSON artifact; interrupted writes never look complete."""
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def extract_zip(raw: bytes, destination: Path):
    if len(raw) > MAX_ZIP:
        raise PortalError('ZIP 超过 100 MB', 413)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 5000 or sum(i.file_size for i in entries) > MAX_EXPANDED:
                raise PortalError('ZIP 解压大小或文件数量超出限制', 413)
            seen = set()
            for item in entries:
                name = item.orig_filename.rstrip('/')
                parts = name.split('/')
                if (not name or chr(92) in name or chr(0) in name or name.startswith('/')
                        or any(p in ('', '.', '..') or ':' in p or p[-1:] in (' ', '.')
                               or re.match(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', p, re.I)
                               or any(ord(c) < 32 for c in p) for p in parts)
                        or stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1):
                    raise PortalError('ZIP 包含不安全路径、链接或加密条目')
                folded = name.casefold()
                if folded in seen:
                    raise PortalError('ZIP 包含大小写重复路径')
                seen.add(folded)
            total = 0
            for item in entries:
                target = destination.joinpath(*PurePosixPath(item.filename).parts)
                if item.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, target.open('xb') as output:
                    while chunk := source.read(1024 * 1024):
                        total += len(chunk)
                        if total > MAX_EXPANDED:
                            raise PortalError('ZIP 解压大小超出限制', 413)
                        output.write(chunk)
    except (zipfile.BadZipFile, OSError, RuntimeError) as error:
        raise PortalError('ZIP 无效或路径冲突：' + str(error)) from error


def repair_module():
    spec = importlib.util.spec_from_file_location('portal_attended_repair', ROOT / 'scripts/harmony_joplin_repair.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def consistency_repair_module():
    from . import consistency_repair
    return consistency_repair


def worker_alive(pid, output):
    """Require a live Python process with this exact wrapper and output argument."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        if os.name == 'nt':
            script = f"[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' | Select-Object ExecutablePath,CommandLine | ConvertTo-Json -Compress"
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], capture_output=True, encoding='utf-8', errors='replace', timeout=8)
            process = json.loads(result.stdout.lstrip('\ufeff'))
            command = process.get('CommandLine', '').replace(chr(92), '/').casefold()
            executable = process.get('ExecutablePath', '')
            return (Path(executable).resolve() == Path(sys.executable).resolve()
                    and any(str(ROOT / 'scripts' / wrapper).replace(chr(92), '/').casefold() in command
                            for wrapper in ('portal_native_job.py', 'portal_three_job.py', 'portal_consistency_job.py'))
                    and str(Path(output).resolve()).replace(chr(92), '/').casefold() in command)
        arguments = Path(f'/proc/{pid}/cmdline').read_bytes().decode().split(chr(0))
        return any(str(ROOT / 'scripts' / wrapper) in arguments for wrapper in ('portal_native_job.py', 'portal_three_job.py', 'portal_consistency_job.py')) and str(Path(output).resolve()) in arguments
    except (OSError, ValueError, TypeError, AttributeError, subprocess.TimeoutExpired):
        return False


class PortalJobs:
    def __init__(self, state_dir=None, model=None, local_model=None):
        self.state_dir = Path(state_dir or ROOT / 'out/testing-portal')
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.sources = Path.home() / 'HapTestPortalRuns'
        self.sources.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.connection_check = None
        self.token = secrets.token_urlsafe(32)
        self.model = model if model is not None else PortalModel()
        if local_model is None:
            from .portal_local_model import PortalLocalModel
            self.local_model = PortalLocalModel()
        else:
            self.local_model = local_model
        self.local_model_error = None
        settings = self.state_dir / 'local-model.json'
        if settings.is_file() and local_model is None:
            try:
                saved = read(settings)
                if not isinstance(saved, dict):
                    raise ModelAPIError('模型配置文件必须为JSON对象，未请求模型')
                if saved.get('provider') == 'deepseek-relay':
                    from .portal_relay_model import PortalRelayModel
                    self.local_model = PortalRelayModel()
                self.local_model.configure(saved)
            except (ValueError, OSError) as error:
                self.local_model_error = str(error)
        self.data = read(self.state_dir / 'state.json') if (self.state_dir / 'state.json').exists() else {'projects': [], 'runs': []}
        for run in self.data['runs']:
            for review in run.get('visualReviews', []):
                if review.get('phase') in ('requested', 'running'):
                    review.update(phase='interrupted', message='服务重启，视觉请求状态未知；保留记录，不自动重复请求。', finishedAt=now())
            # Existing attended handoffs remain readable as explicitly historical mode.
            if run.get('phase') == 'awaiting_model_response' and not run.get('repairMode'):
                run['repairMode'] = 'manual'
            if run.get('isActive'):
                if run.get('repairMode') == 'automatic' and run.get('phase') in ('model_generating', 'model_response_ready'):
                    run.update(isActive=False, phase='model_error', modelError='服务重启时模型请求状态未确认；不会自动再次调用 API，请显式重试或恢复已保存回复。',
                               stageMessage='模型流程中断；已保存回复可恢复，请显式重试。', updatedAt=now())
                else:
                    run.update(isActive=False, phase='interrupted', stageMessage='服务已重启；任务中断，请重新开始。', updatedAt=now())
        for run in self.data['runs']:
            if run.get('repairMode') == 'automatic' and self._resumable_model_child(run) is not None:
                run.update(phase='model_error', isActive=False, modelError='GPT API 回复已保存；关联子轮尚未应用补丁，显式重试会恢复同一子轮，不会再次调用 API。',
                           stageMessage='服务重启后等待恢复已保存的 GPT 回复', updatedAt=now())
        self.save()

    def save(self):
        with self.lock:
            target = self.state_dir / 'state.json'
            temporary = target.with_suffix('.tmp')
            temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(target)

    def project(self, identifier):
        for project in self.data['projects']:
            if project['id'] == identifier: return project
        raise PortalError('项目不存在', 404)

    def run(self, identifier):
        for run in self.data['runs']:
            if run['id'] == identifier: return run
        raise PortalError('测试不存在', 404)

    def qualify(self, folder, identifier, name, kind):
        roots = [p.parent for p in folder.rglob('build-profile.json5') if (p.parent / 'AppScope/app.json5').is_file()]
        source = roots[0] if len(roots) == 1 else folder
        application = None
        try:
            if len(roots) != 1:
                raise ValueError('需要唯一的 Harmony Stage 工程')
            application = portal_application.inspect_project(source)
            reason = '已识别 Harmony Stage 应用；动态探索范围以实际观测为准。'
        except (ValueError, OSError, KeyError) as error:
            reason = '暂不支持：' + str(error)
        project = dict(id=identifier, name=name, sourceKind=kind, fileCount=sum(p.is_file() for p in folder.rglob('*')),
                       bundle=application.get('bundle') if application else None, application=application,
                       supported=application is not None, reason=reason, createdAt=now(), source=str(source),
                       sourceHashes=tree_hashes(source, IGNORED_SOURCE_NAMES))
        if application:
            from .portal_source import preflight
            project['preflight'] = preflight(source)
        self.data['projects'].append(project)
        self.save()
        return project

    def upload(self, raw, filename):
        with self.lock:
            identifier = 'p' + uuid.uuid4().hex[:16]
            folder = self.sources / identifier
            folder.mkdir()
            try:
                if len(raw) > MAX_ZIP: raise PortalError('ZIP 超过 100 MB', 413)
                (folder / 'original.zip').write_bytes(raw)
                extract_zip(raw, folder / 'uploaded')
                return self.qualify(folder / 'uploaded', identifier, Path(filename.replace('\\', '/')).name[:180], 'zip')
            except Exception:
                absolute = folder.resolve()
                root = self.sources.resolve()
                if absolute == root or not absolute.is_relative_to(root):
                    raise PortalError('上传清理路径超出专用目录，已停止清理', 409)
                shutil.rmtree(absolute)
                raise

    def sample(self):
        with self.lock:
            identifier = 'p' + uuid.uuid4().hex[:16]
            folder = self.sources / identifier / 'uploaded'
            copy_source(Path.home() / 'HapTestHarmony211018-build', folder)
            return self.qualify(folder, identifier, 'Joplin 开源示例', 'sample')

    def active(self):
        if self.connection_check is not None:
            return self.connection_check
        for run in self.data['runs']:
            self.refresh_worker(run)
        return next((r for r in self.data['runs'] if r.get('isActive') or any(
            review.get('phase') in ('requested','running') for review in r.get('visualReviews', []))), None)

    def new_run(self, project, parent=None, *, link_parent=False, **metadata):
        if self.active(): raise PortalError('已有测试或修复任务运行中', 409)
        identifier = 'r' + uuid.uuid4().hex[:16]
        run = dict(id=identifier, projectId=project['id'], projectName=project['name'], parentRunId=parent,
                   phase='preparing', isActive=True, createdAt=now(), updatedAt=now(), stageMessage='准备独立源码副本', checks=[], actionsCount=0,
                   lastAction=None, reportUrl=None, latestScreenshotUrl=None, logTail='', reportSha256=None, approval=None,
                   handoffUrl=None, canApprove=False, canImportResponse=False, scope=SCOPE, testMode='phone',
                   output=str(ROOT / 'out/portal-runs' / identifier))
        Path(run['output']).mkdir(parents=True)
        run.update(metadata)
        if run['testMode'] in (portal_three.MODE, portal_consistency.MODE):
            run['scope'] = portal_consistency.SCOPE if run['testMode'] == portal_consistency.MODE else portal_three.SCOPE
        self.data['runs'].append(run)
        if link_parent:
            self.run(parent)['responseRunId'] = identifier
        self.save()
        return run

    def start(self, project_id, *, test_mode='phone', execution_mode=None):
        with self.lock:
            if self.active(): raise PortalError('已有测试或模型任务运行中', 409)
            if test_mode not in ('phone', portal_three.MODE, portal_consistency.MODE): raise PortalError('不支持的测试模式', 422)
            mode = ('sequential' if test_mode == portal_consistency.MODE else 'parallel') if execution_mode is None else execution_mode
            if mode not in ('sequential','parallel') or (test_mode != portal_consistency.MODE and mode != 'parallel'):
                raise PortalError('该测试模式不支持所选采集方式', 422)
            project = self.project(project_id)
            if not project['supported']: raise PortalError(project['reason'], 422)
            application = project.get('application')
            if application is None and test_mode == portal_consistency.MODE:
                try:
                    application = portal_application.inspect_project(Path(project['source']))
                except (ValueError, OSError, KeyError):
                    raise PortalError('无法识别保留工程，请重新上传。', 422)
            if test_mode != portal_consistency.MODE and application and not application.get('legacySupported'):
                raise PortalError('手机八任务与旧三端试验仅支持已知 Joplin 页面和仓储。', 422)
            if test_mode == portal_consistency.MODE and not application:
                raise PortalError('动态模式需要可识别的 Harmony Stage 工程。', 422)
            if test_mode == portal_consistency.MODE:
                from .portal_source import preflight
                project['preflight'] = preflight(Path(project['source']))
                self.save()
                if project['preflight']['status'] != 'ready':
                    raise PortalError('源码预检未通过：' + '；'.join(item['message'] for item in project['preflight']['issues'] if item.get('severity') == 'error'), 422)
            run = self.new_run(project, testMode=test_mode, executionMode=mode)
            threading.Thread(target=self.execute, args=(run['id'],), daemon=True).start()
            return self.public_run(run)

    def update(self, run, **values):
        with self.lock:
            run.update(values, updatedAt=now())
            self.save()

    def command(self, argv, cwd, log, env=None, timeout=300):
        with log.open('w', encoding='utf-8') as output:
            output.write(json.dumps(argv, ensure_ascii=True) + '\n'); output.flush()
            try:
                if any(Path(str(part)).name in ('portal_native_job.py', 'portal_three_job.py', 'portal_consistency_job.py') for part in argv):
                    # The independent worker owns the device lock and must outlive HTTP restarts.
                    detached = ({'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                                if os.name == 'nt' else {'start_new_session': True})
                    process = subprocess.Popen(argv, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, env=env, **detached)
                    return process.wait(timeout=timeout)
                result = subprocess.run(argv, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, env=env,
                                        encoding='utf-8', errors='replace', timeout=timeout)
            except subprocess.TimeoutExpired as error:
                raise RuntimeError('命令超过等待期限；请查看日志。') from error
        return result.returncode

    def execute(self, identifier, response=None):
        run = self.run(identifier)
        output = Path(run['output'])
        try:
            if run['parentRunId']:
                parent = self.run(run['parentRunId'])
                dynamic = run.get('testMode') == portal_consistency.MODE
                repair = consistency_repair_module() if dynamic else repair_module()
                self.validate_approval(parent)
                repair_dir = Path(parent['output']) / 'repair'
                automatic = run.get('repairMode') == 'automatic'
                response_path = output / ('api-model-response.json' if automatic else 'attended-response.json')
                write(response_path, response)
                self.update(run, phase='building', stageMessage='应用已审阅报告的本地模型补丁并隔离构建' if dynamic else '应用已审批报告的 GPT API 修复并构建' if automatic else '应用历史人工模型回复并构建')
                repair.apply(repair_dir, response_path)
                if automatic:
                    patch_path = repair_dir / 'patch.json'
                    exported = read(patch_path)
                    exported.update(origin='local-model-consistency-repair' if dynamic else 'openai-responses-api-harmony-report-response',
                                    collaboration=self.api_collaboration(run), modelInvocation=run['modelInvocation'])
                    write(patch_path, exported)
                repair.build(repair_dir)
                source = Path(read(repair_dir / 'model-handoff.json')['candidate'])
                hap = Path(read(repair_dir / 'build.json')['hap'])
            else:
                source = self.sources / (identifier + '-source')
                project = self.project(run['projectId'])
                uploaded = Path(project['source'])
                if tree_hashes(uploaded, IGNORED_SOURCE_NAMES) != project['sourceHashes']:
                    raise RuntimeError('保留的上传源码已变化，请重新上传后测试。')
                copy_source(uploaded, source)
                profile = source / 'build-profile.json5'
                original = profile.read_text(encoding='utf-8-sig')
                dynamic = run.get('testMode') == portal_consistency.MODE
                adapted = original if dynamic else re.sub(r'(["\'](?:targetSdkVersion|compatibleSdkVersion)["\']\s*:\s*["\'])[^"\']*\(24\)(["\'])', r'\g<1>6.0.1(21)\2', original)
                if adapted != original:
                    profile.write_text(adapted, encoding='utf-8')
                (output / 'build-adaptation.json').write_text(json.dumps({'sdk24To21': adapted != original, 'uploadedSourcePreserved': True,
                    'path': 'build-profile.json5', 'beforeSha256': hashlib.sha256(original.encode('utf-8')).hexdigest(),
                    'afterSha256': hashlib.sha256(adapted.encode('utf-8')).hexdigest(), 'before': original, 'after': adapted}, ensure_ascii=False, indent=2), encoding='utf-8')
                toolchain = read(ROOT / 'out/harmony-app-qualification-20261018/toolchain.json')
                environment = dict(os.environ, **toolchain['session_environment'])
                before = tree_hashes(source, IGNORED_SOURCE_NAMES)
                self.update(run, phase='building', stageMessage='正在构建真实 HAP', source=str(source))
                dynamic = run.get('testMode') == portal_consistency.MODE
                application = portal_application.inspect_project(source) if dynamic else None
                command = portal_application.build_command(toolchain['command'], application) if dynamic else toolchain['command']
                code = self.command(command, source, output / 'build.log', environment)
                hap = portal_application.select_hap(source, application) if dynamic and code == 0 else source / 'entry/build/default/outputs/default/entry-default-unsigned.hap'
                if code or 'BUILD SUCCESSFUL' not in (output / 'build.log').read_text(encoding='utf-8', errors='replace') or not hap.is_file() or before != tree_hashes(source, IGNORED_SOURCE_NAMES):
                    raise RuntimeError('构建失败或源码发生变化；请查看构建日志。')
            dynamic = run.get('testMode') == portal_consistency.MODE
            if dynamic:
                application = portal_application.inspect_project(source)
                compiled = portal_application.read_hap(hap)
                if (any(compiled.get(key) != application.get(key) for key in ('bundle','module','ability'))
                        or not set(portal_three.ROLES).issubset(set(compiled.get('deviceTypes', [])))):
                    raise RuntimeError('构建HAP的启动元数据或设备类型不支持手机、平板、2in1；未重写清单。')
            three = run.get('testMode') in (portal_three.MODE, portal_consistency.MODE)
            wrapper = 'portal_consistency_job.py' if dynamic else 'portal_three_job.py' if three else 'portal_native_job.py'
            argv = [sys.executable, '-X', 'utf8', str(ROOT / 'scripts' / wrapper), '--source', str(source), '--hap', str(hap), '--out', str(output)]
            if three:
                baseline = output / ('consistency-build.json' if dynamic else 'three-device-build.json')
                portal_three.write_build_baseline(source, hap, baseline)
                argv.extend(['--baseline', str(baseline)])
                if dynamic and run.get('parentRunId'):
                    handoff = read(Path(self.run(run['parentRunId'])['output']) / 'repair/model-handoff.json')
                    argv.extend(['--plan', handoff['plan_path']])
                if dynamic:
                    argv.extend(['--execution-mode', run.get('executionMode','parallel')])
            self.update(run, phase='device', stageMessage='复用或启动手机、平板和2in1，核实实际API21目标' if three else '检查固定测试手机；首次启动可能需要数分钟', source=str(source))
            code = self.command(argv, ROOT, output / 'device-worker.log', dict(os.environ, PYTHONIOENCODING='utf-8'), timeout=1800)
            self.finish_native(run, code)
        except Exception as error:
            (output / 'error.txt').write_text(str(error), encoding='utf-8')
            self.update(run, phase='error', isActive=False, stageMessage=str(error))

    def finish_native(self, run, returncode):
        if run.get('testMode') in (portal_three.MODE, portal_consistency.MODE):
            integration = portal_consistency if run.get('testMode') == portal_consistency.MODE else portal_three
            values = integration.finish_values(run, returncode)
            if run.get('testMode') == portal_consistency.MODE and values['phase'] == 'awaiting_review' and run.get('parentRunId'):
                repair_dir = Path(self.run(run['parentRunId'])['output']) / 'repair'
                try:
                    consistency_repair_module().accept(repair_dir, Path(run['output']) / 'consistency/report.json')
                    values['acceptance'] = read(repair_dir / 'acceptance.json')
                except (ValueError, OSError, KeyError) as error:
                    values['acceptance'] = dict(accepted=False, error=str(error))
            if any(run.get(key) != value for key, value in values.items()): self.update(run, **values)
            return
        report_path = Path(run['output']) / 'native/report.json'
        try:
            report = read(report_path)
            verdict = report.get('verdict')
            complete = (bool(report.get('finished_at')) and repair_module().complete_observations(report)
                        and report.get('tests_unchanged') is True and report.get('source_unchanged') is True)
            failed = any(check.get('status') == 'failed' for check in report.get('checks', []))
            expected = 1 if failed else 0
            valid = complete and verdict == ('failed' if failed else 'passed') and returncode == expected
            values = dict(reportSha256=sha(report_path), verdict=verdict)
        except (OSError, ValueError, TypeError, KeyError):
            valid = False
            values = {}
        message = '测试完成，请审阅真实报告' if valid else '设备或测试执行错误，业务结果不完整；请查看原始报告和执行日志。'
        error = Path(run['output']) / 'error.txt'
        if not valid and error.is_file():
            message += ' ' + error.read_text(encoding='utf-8', errors='replace')[:1000]
        values.update(phase='awaiting_review' if valid else 'error', isActive=False, stageMessage=message)
        if valid and run.get('parentRunId'):
            # The same acceptance path runs after normal execution and orphan recovery.
            # Existing accept re-reads actual source, build, HAP, evidence and frozen tests.
            with self.lock:
                try:
                    parent = self.run(run['parentRunId'])
                    repair_dir = Path(parent['output']) / 'repair'
                    try:
                        repair_module().accept(repair_dir, report_path)
                    except SystemExit as error:
                        if error.code not in (None, 0, 2): raise RuntimeError('验收工具异常退出') from error
                    acceptance = read(repair_dir / 'acceptance.json')
                    if run.get('repairMode') == 'automatic':
                        acceptance.update(collaboration=self.api_collaboration(run), origin='openai-responses-api-harmony-report-response',
                                          modelInvocation=run['modelInvocation'])
                        write(repair_dir / 'acceptance.json', acceptance)
                except Exception as error:
                    acceptance = dict(accepted=False, guards={'acceptance_evaluation_completed': False}, error=str(error))
                values['acceptance'] = acceptance
                # Commit acceptance and the terminal state together. A crash before
                # this update leaves the worker's completed round recoverable.
                if any(run.get(key) != value for key, value in values.items()): self.update(run, **values)
        elif any(run.get(key) != value for key, value in values.items()):
            self.update(run, **values)

    def refresh_worker(self, run):
        if run.get('phase') not in ('device', 'testing', 'interrupted', 'error'):
            return
        path = Path(run.get('output', '')) / 'device-worker.json'
        if not path.is_file():
            return
        try:
            worker = read(path)
            phase = worker.get('phase')
            if phase in ('device', 'testing'):
                if worker_alive(worker.get('pid'), run['output']):
                    values = dict(phase=phase, isActive=True, stageMessage=worker.get('message') or '独立测试任务仍在执行')
                else:
                    values = dict(phase='interrupted', isActive=False, stageMessage='独立测试进程已不可核实，未记录完成；请检查日志。')
                if any(run.get(key) != value for key, value in values.items()): self.update(run, **values)
            elif phase in ('finished', 'error') and worker.get('finishedAt'):
                if phase == 'finished':
                    self.finish_native(run, worker.get('returncode'))
                else:
                    values = dict(phase='error', isActive=False, stageMessage=worker.get('message') or '设备或测试执行失败，请查看日志。')
                    if any(run.get(key) != value for key, value in values.items()): self.update(run, **values)
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def valid_report(self, run, visual=None):
        if run.get('testMode') == portal_consistency.MODE:
            path = Path(run['output']) / 'consistency/report.json'
            if not path.is_file() or not run.get('reportSha256') or sha(path) != run['reportSha256']:
                raise PortalError('报告内容已变化或尚未完成', 409)
            report = read(path)
            visual = visual or (run.get('approval') or {}).get('visualSelection')
            if report.get('verdict') != 'failed' and not visual:
                raise PortalError('仅完整的一致性差异报告可以申请修复；通过或执行错误不可修复', 409)
            try:
                portal_consistency.validate_complete_report(report, path.parent, 0 if report.get('verdict') == 'passed' else 1)
                if visual:
                    from . import visual_consistency
                    visual_consistency.validate_selection(visual, path)
            except (ValueError, OSError, KeyError, TypeError) as error:
                raise PortalError('动态报告不满足修复条件：' + str(error), 409) from error
            return path
        if run.get('testMode') == portal_three.MODE:
            raise PortalError('三端最小业务试验尚未接入模型修复；请审阅实际报告。', 409)
        path = Path(run['output']) / 'native/report.json'
        if not path.is_file() or not run.get('reportSha256') or sha(path) != run['reportSha256']:
            raise PortalError('报告内容已变化或尚未完成', 409)
        report = read(path)
        repair = repair_module()
        if (not report.get('finished_at') or report.get('verdict') != 'failed' or not repair.complete_observations(report)
                or report.get('source_unchanged') is not True or report.get('tests_unchanged') is not True
                or not report.get('test_hashes')):
            raise PortalError('仅完整业务失败报告可以申请修复；通过或执行错误不可修复', 409)
        if tree_hashes(Path(report['source']), IGNORED_SOURCE_NAMES) != report.get('source_hashes'):
            raise PortalError('报告对应的源码已变化', 409)
        if any(not (ROOT / p).is_file() or sha(ROOT / p) != h for p, h in report['test_hashes'].items()):
            raise PortalError('冻结测试已变化', 409)
        return path

    def validate_approval(self, run):
        self.valid_report(run)
        if not run.get('approval') or run['approval']['reportSha256'] != run['reportSha256']:
            raise PortalError('请先审批当前报告', 409)
        if run.get('testMode') == portal_consistency.MODE:
            handoff = read(Path(run['output'])/'repair/model-handoff.json')
            if handoff.get('visual_selection') != run['approval'].get('visualSelection'):
                raise PortalError('模型交接的视觉范围与本轮人工确认不符', 409)
            if handoff.get('source_ranges', {}) != run['approval'].get('sourceRanges', {}):
                raise PortalError('模型交接的源码范围与本轮人工确认不符', 409)

    def approve(self, identifier, report_hash, *, visual=None, source_ranges=None):
        with self.lock:
            run = self.run(identifier)
            if self.active() or run['phase'] != 'awaiting_review' or report_hash != run.get('reportSha256') or run.get('approval') or run.get('responseRunId'):
                raise PortalError('报告未完成、审批哈希不匹配或已有任务运行', 409)
            dynamic = run.get('testMode') == portal_consistency.MODE
            if source_ranges is not None and not dynamic:
                raise PortalError('源码范围仅适用于动态一致性修复', 409)
            selection = None
            if visual is not None:
                if not dynamic or not isinstance(visual, dict) or set(visual) != {'reviewId','candidateIds'}:
                    raise PortalError('视觉修复需要明确的复核记录与候选选择', 409)
                from . import visual_consistency
                folder = self.visual_directory(run, visual['reviewId'])
                try:
                    selection = visual_consistency.select_candidates(Path(run['output'])/'consistency/report.json', folder, visual['candidateIds'])
                except (ValueError, OSError, KeyError, TypeError) as error:
                    raise PortalError('视觉人审绑定失败：' + str(error), 409) from error
            baseline = self.valid_report(run, selection)
            model = self.local_model if dynamic else self.model
            if not model.public()['configured']:
                raise PortalError('请先配置已部署的本地模型地址与模型名；尚未申请修复' if dynamic else '请先在工作台配置 GPT API 密钥；尚未审批或准备修复', 409)
            self.update(run, phase='preparing_repair', isActive=True, repairMode='automatic', stageMessage='准备已审阅报告的本地模型请求' if dynamic else '准备已审批报告的 GPT API 请求')
            try:
                candidate = self.sources / (identifier + '-candidate')
                if dynamic:
                    options = {'visual_selection': selection} if selection else {}
                    if source_ranges is not None:
                        options['source_ranges'] = source_ranges
                    consistency_repair_module().prepare(baseline, Path(run['output']) / 'repair', candidate,
                                                        include_images=bool(model.public().get('visionEnabled')), **options)
                else:
                    repair_module().prepare(baseline, Path(run['output']) / 'repair', candidate)
                handoff_path = Path(run['output']) / 'repair/model-handoff.json'
                handoff = read(handoff_path)
                handoff.update(collaboration='Local model repair after per-report human review; device acceptance is separate.' if dynamic else 'Automatic OpenAI Responses API repair; report approved before request.',
                               origin='local-model-consistency-repair' if dynamic else 'openai-responses-api-harmony-report-response', approved_report_sha256=report_hash)
                write(handoff_path, handoff)
                run.update(approval={'reportSha256': report_hash, 'approvedAt': now(), 'mode':'automatic'},
                           handoffUrl=f'/artifacts/{identifier}/repair/model-handoff.json')
                if selection:
                    run['approval']['visualSelection'] = selection
                if source_ranges is not None:
                    run['approval']['sourceRanges'] = handoff['source_ranges']
                attempt = self._claim_model_attempt(run)
            except Exception as error:
                self.update(run, phase='error', isActive=False, stageMessage=str(error))
                raise PortalError(str(error), 409) from error
            result = self.public_run(run)
            self._dispatch_model_generation(run, attempt)
            return result

    def visual_directory(self, run, review_id):
        if (not isinstance(review_id, str) or not re.fullmatch(r'v[a-f0-9]{16}', review_id)
                or not any(r.get('id') == review_id and r.get('phase') == 'completed'
                           for r in run.get('visualReviews', []))):
            raise PortalError('当前测试没有该已完成的视觉复核', 409)
        return Path(run['output'])/'consistency-visual'/review_id

    def confirm_visual_fix(self, identifier, report_hash, review_id):
        with self.lock:
            run = self.run(identifier)
            if (self.active() or run.get('testMode') != portal_consistency.MODE
                    or run.get('phase') != 'awaiting_review' or not run.get('parentRunId')
                    or report_hash != run.get('reportSha256')):
                raise PortalError('需要已完成的视觉修复复测与当前报告', 409)
            path = Path(run['output'])/'consistency/report.json'
            if sha(path) != report_hash:
                raise PortalError('复测报告已变化', 409)
            parent = self.run(run['parentRunId'])
            try:
                result = consistency_repair_module().confirm_visual(Path(parent['output'])/'repair', path,
                                                                    self.visual_directory(run, review_id))
            except (ValueError, OSError, KeyError, TypeError) as error:
                raise PortalError('视觉修复尚不可接受：' + str(error), 409) from error
            self.update(run, acceptance=result)
            return self.public_run(run)

    @staticmethod
    def api_collaboration(run):
        invocation = run.get('modelInvocation') or {}
        if invocation.get('provider') == 'deepseek-relay':
            return (f"DeepSeek via user-selected third-party relay; model={invocation.get('model')}; "
                    'per-report human review, isolated patch/build and frozen-plan native retest.')
        if invocation.get('provider') == 'local':
            return f"Local model repair after per-report human review; model={invocation.get('model')}; isolated patch/build and frozen-plan native retest."
        return ('Automatic OpenAI Responses API repair after per-report human approval; '
                f"model={invocation.get('model')}; responseId={invocation.get('responseId')}; "
                'local patch, build and native retest workflow.')

    def configure_model(self, payload):
        with self.lock:
            if self.active():
                raise PortalError('已有任务运行中，结束后再修改模型设置', 409)
            try:
                return self.model.configure(payload)
            except ModelAPIError as error:
                raise PortalError(str(error), 400) from error

    def check_model(self):
        return self._check_connection(self.model)

    def _check_connection(self, client):
        with self.lock:
            if self.active():
                raise PortalError('已有任务运行中，暂不额外请求模型', 409)
            self.connection_check = dict(id='connection-check', phase='model_check', isActive=True)
        try:
            return client.check()
        except (ModelAPIError, ValueError) as error:
            raise PortalError(str(error), 502) from error
        finally:
            with self.lock:
                self.connection_check = None

    def configure_local_model(self, payload):
        with self.lock:
            if self.active():
                raise PortalError('已有任务运行中，结束后再修改本地模型设置', 409)
            try:
                if not isinstance(payload, dict):
                    raise ModelAPIError('模型设置无效')
                provider = payload.get('provider', self.local_model.public().get('provider', 'local'))
                if provider not in ('local', 'deepseek-relay'):
                    raise ModelAPIError('未知模型提供方')
                client = self.local_model
                if provider != client.public().get('provider', 'local'):
                    from .portal_local_model import PortalLocalModel
                    from .portal_relay_model import PortalRelayModel
                    client = PortalRelayModel() if provider == 'deepseek-relay' else PortalLocalModel()
                settings = dict(payload)
                if provider == 'local':
                    settings.pop('provider', None)
                value = client.configure(settings)
                fields = ('endpoint','protocol','model','visionEnabled','requestTimeoutSeconds')
                if provider == 'deepseek-relay':
                    fields += ('provider','maxRequestsPerAction')
                write(self.state_dir / 'local-model.json', {key:value[key] for key in fields})
                self.local_model = client
                self.local_model_error = None
                return value
            except (ValueError, OSError) as error:
                raise PortalError(str(error), 400) from error

    def check_local_model(self):
        return self._check_connection(self.local_model)

    def request_visual(self, identifier, report_hash, checkpoint_id):
        from . import visual_consistency
        with self.lock:
            run = self.run(identifier)
            if (self.active() or run.get('testMode') != portal_consistency.MODE
                    or run.get('phase') != 'awaiting_review' or not report_hash
                    or report_hash != run.get('reportSha256')):
                raise PortalError('需要当前完整动态报告，且不能有其他活动任务', 409)
            settings = self.local_model.public()
            if not settings.get('configured') or settings.get('visionEnabled') is not True:
                raise PortalError('请先配置支持视觉的本地模型并保存视觉开关', 409)
            report_path = Path(run['output']) / 'consistency/report.json'
            if sha(report_path) != report_hash:
                raise PortalError('报告内容已变化，未发起视觉请求', 409)
            try:
                handoff = visual_consistency.prepare(report_path, checkpoint_id)
            except (ValueError, OSError, KeyError, TypeError) as error:
                raise PortalError('视觉证据未就绪：' + str(error), 409) from error
            review = dict(id='v'+uuid.uuid4().hex[:16], reportSha256=report_hash, checkpointId=checkpoint_id,
                          phase='requested', startedAt=now(), message='等待显式请求的本地视觉复核')
            run.setdefault('visualReviews', []).append(review)
            self.save()
            try:
                threading.Thread(target=self._run_visual, args=(identifier,review['id'],handoff), daemon=True).start()
            except Exception as error:
                review.update(phase='error', message='视觉线程未启动，未重复请求', finishedAt=now())
                self.save()
                raise PortalError(review['message'], 409) from error
            return self.public_run(run)

    def _run_visual(self, identifier, review_id, handoff):
        from . import visual_consistency
        run = self.run(identifier)
        review = next(item for item in run['visualReviews'] if item['id'] == review_id)
        directory = Path(run['output']) / 'consistency-visual' / review_id
        try:
            with self.lock:
                if review.get('phase') != 'requested': return
                review.update(phase='running', message='正在请求本地视觉候选；不会修改原检查结果')
                self.save()
            visual_consistency.invoke(self.local_model, handoff, directory)
            with self.lock:
                review.update(phase='completed', finishedAt=now(), message='视觉候选已保存，请人工复核')
                self.save()
        except Exception as error:
            with self.lock:
                review.update(phase='error', finishedAt=now(), message=str(error))
                self.save()

    def visual_values(self, run):
        values = dict(visualReviews=[], visualCheckpoints=[], canVisualReview=False, visualRepairPending=False)
        if run.get('testMode') != portal_consistency.MODE: return values
        report_path = Path(run['output']) / 'consistency/report.json'
        if report_path.is_file():
            try:
                report = read(report_path)
                values['visualCheckpoints'] = [dict(id=p['id'], label=p['label']) for p in report.get('checkpoints', [])]
                values['canVisualReview'] = (run.get('phase') == 'awaiting_review' and report.get('origin') == 'live-native'
                    and report.get('verdict') in ('passed','failed') and bool(run.get('reportSha256'))
                    and sha(report_path) == run['reportSha256'])
            except (ValueError, OSError, KeyError, TypeError): pass
        for record in run.get('visualReviews', [])[-10:]:
            public = dict(record)
            if public.get('phase') == 'completed':
                from . import visual_consistency
                try:
                    folder = Path(run['output']) / 'consistency-visual' / record['id']
                    result = read(folder/'result.json')
                    visual_consistency.validate_saved(result, report_path, folder)
                    public.update(result=result, resultUrl=f'/artifacts/{run["id"]}/consistency-visual/{record["id"]}/result.json',
                                  canRepair=bool(result['findings']) and values['canVisualReview'] and not run.get('approval') and not run.get('responseRunId'))
                except (ValueError,OSError,KeyError,TypeError) as error:
                    public.update(phase='invalid', message='视觉证据不再可核验：' + str(error))
            values['visualReviews'].append(public)
        if run.get('parentRunId'):
            parent = self.run(run['parentRunId'])
            selection = (parent.get('approval') or {}).get('visualSelection')
            if selection:
                values['visualRepairPending'] = not (run.get('acceptance') or {}).get('accepted', False)
                for review in values['visualReviews']:
                    result = review.get('result') or {}
                    review['canConfirmFix'] = (values['visualRepairPending'] and values['canVisualReview']
                        and result.get('checkpoint_id') == selection['checkpoint_id']
                        and result.get('findings') == [])
        return values

    def _claim_model_attempt(self, run):
        attempt = dict(id='a' + uuid.uuid4().hex[:16], reportSha256=run['reportSha256'],
                       status='requested', startedAt=now())
        run.setdefault('modelAttempts', []).append(attempt)
        self.update(run, phase='model_generating', isActive=True, modelError=None, modelInvocation=None,
                    stageMessage='正在请求已部署的本地模型生成补丁' if run.get('testMode') == portal_consistency.MODE else '正在调用 GPT API 生成修复；此请求可能产生费用')
        return attempt

    def _dispatch_model_generation(self, run, attempt):
        try:
            threading.Thread(target=self.generate_model, args=(run['id'], attempt['id']), daemon=True).start()
        except Exception as error:
            attempt.update(status='error', finishedAt=now(), error=str(error))
            self.update(run, phase='model_error', isActive=False, modelError=str(error), stageMessage='模型请求尚未启动，请显式重试')
            raise PortalError('模型请求线程未启动，可显式重试', 409) from error

    def _dispatch_model_child(self, parent, child, response):
        try:
            threading.Thread(target=self.execute, args=(child['id'], response), daemon=True).start()
        except Exception as error:
            with self.lock:
                child.update(phase='interrupted', isActive=False, updatedAt=now(), stageMessage='复测线程尚未启动；保留同一子轮等待恢复')
                self.update(parent, phase='model_error', isActive=False, modelError=str(error), stageMessage='GPT 回复已保存，可显式恢复同一子轮')
            raise PortalError('复测线程未启动，已保存模型回复可以恢复', 409) from error

    def _attempt_dir(self, run, attempt):
        return Path(run['output']) / 'repair/model-attempts' / attempt['id']

    def _saved_model_result(self, run):
        attempts = run.get('modelAttempts') or []
        if not attempts:
            return None
        attempt = attempts[-1]
        if attempt.get('reportSha256') != run.get('reportSha256'):
            return None
        directory = self._attempt_dir(run, attempt)
        if run.get('testMode') == portal_consistency.MODE:
            saved = self.local_model.recover(read(Path(run['output']) / 'repair/model-handoff.json'), directory)
            return saved if saved and saved.get('response', {}).get('edits') else None
        path = directory / 'result.json'
        if path.is_file():
            result = read(path)
            if isinstance(result.get('response'), dict) and isinstance(result['response'].get('edits'), list) and result['response']['edits']:
                return result
        elif (directory / 'response.json').is_file() and (directory / 'invocation.json').is_file():
            # A process can stop after the paid response was saved but before the
            # normalized result was published. Reuse the client's exact validators.
            from .portal_model import _output, _patch
            raw = read(directory / 'response.json')
            handoff = read(Path(run['output']) / 'repair/model-handoff.json')
            try:
                response = _patch(_output(raw), handoff)
            except ModelAPIError:
                return None
            invocation = read(directory / 'invocation.json')
            invocation.update(model=raw.get('model', invocation.get('requestedModel')),
                              responseId=raw.get('id'), usage=raw.get('usage'), status='completed',
                              recoveredAt=now(), recoveredFromSavedResponse=True)
            invocation.pop('error', None)
            result = dict(response=response, invocation=invocation)
            write(directory / 'parsed-response.json', response)
            write(directory / 'invocation.json', invocation)
            write(path, result)
            if response['edits']:
                return result
        return None

    def _resumable_model_child(self, run):
        if not run.get('responseRunId'):
            return None
        child = self.run(run['responseRunId'])
        repair = Path(run['output']) / 'repair'
        if (child.get('repairMode') == 'automatic' and child.get('phase') == 'interrupted'
                and child.get('modelAttemptId') == (run.get('modelAttempts') or [{}])[-1].get('id')
                and not (repair / 'patch.json').exists()
                and not (Path(child['output']) / 'device-worker.json').exists()):
            return child
        return None

    def _link_model_child(self, parent, result):
        """The child and parent pointer share one atomic state replacement."""
        with self.lock:
            self.validate_approval(parent)
            handoff_path = Path(parent['output']) / 'repair/model-handoff.json'
            handoff = read(handoff_path)
            if parent.get('testMode') != portal_consistency.MODE:
                handoff.update(modelInvocation=result['invocation'],
                               collaboration=self.api_collaboration({'modelInvocation':result['invocation']}))
                write(handoff_path, handoff)
            attempt = parent['modelAttempts'][-1]
            attempt.update(status='completed', invocation=result['invocation'], finishedAt=now())
            attempt.pop('error', None)
            if parent.get('responseRunId'):
                child = self._resumable_model_child(parent)
                if child is None:
                    raise PortalError('关联子轮已开始应用，不能重复运行同一模型回复', 409)
                parent.update(phase='repair_started', isActive=False, modelError=None,
                              modelInvocation=result['invocation'], stageMessage='恢复已保存 GPT 回复的关联子轮', updatedAt=now())
                self.update(child, phase='preparing', isActive=True, stageMessage='恢复已审批报告的 GPT 修复，无新增模型调用')
                return child
            other = self.active()
            if other is not None and other['id'] != parent['id']:
                raise PortalError('已有其他测试或修复任务运行中', 409)
            parent.update(phase='repair_started', isActive=False, modelError=None,
                          modelInvocation=result['invocation'], stageMessage='GPT API 回复已保存，自动应用并开始复测', updatedAt=now())
            return self.new_run(self.project(parent['projectId']), parent['id'], link_parent=True,
                                repairMode='automatic', modelAttemptId=parent['modelAttempts'][-1]['id'],
                                modelInvocation=result['invocation'], testMode=parent.get('testMode', 'phone'),
                                executionMode=parent.get('executionMode','parallel'))

    def generate_model(self, identifier, attempt_id):
        run = self.run(identifier)
        attempt = next(a for a in run['modelAttempts'] if a['id'] == attempt_id)
        try:
            with self.lock:
                if (run.get('phase') != 'model_generating' or run['modelAttempts'][-1]['id'] != attempt_id
                        or attempt.get('status') != 'requested'):
                    return
                self.validate_approval(run)
                handoff = read(Path(run['output']) / 'repair/model-handoff.json')
                attempt['status'] = 'generating'
                self.save()
            # The potentially slow network call must never own the state lock.
            model = self.local_model if run.get('testMode') == portal_consistency.MODE else self.model
            options = {}
            if attempt.get('resumeFrom') and handoff.get('source_batches'):
                previous = next(a for a in run['modelAttempts'] if a['id'] == attempt['resumeFrom'])
                options['resume_dir'] = self._attempt_dir(run, previous)
            result = model.generate(handoff, self._attempt_dir(run, attempt), **options)
            write(self._attempt_dir(run, attempt) / 'result.json', result)
            with self.lock:
                attempt.update(status='completed', finishedAt=now(), invocation=result['invocation'])
                self.update(run, modelInvocation=result['invocation'], phase='model_response_ready')
            if not isinstance(result.get('response'), dict) or not result['response'].get('edits'):
                raise ModelAPIError('本地模型未提供可应用的 edits；这是弃答，未创建修复子轮，可审阅后显式重试' if run.get('testMode') == portal_consistency.MODE else 'GPT API 未提供可应用的修复 edits；回复已保存，可审阅后显式重试')
            child = self._link_model_child(run, result)
            self._dispatch_model_child(run, child, result['response'])
        except Exception as error:
            # API errors are already sanitized by PortalModel. Do not retry here.
            with self.lock:
                attempt.update(status='error', finishedAt=now(), error=str(error))
                invocation_path = self._attempt_dir(run, attempt) / 'invocation.json'
                if invocation_path.is_file():
                    try:
                        invocation = read(invocation_path)
                        attempt['invocation'] = invocation
                        run['modelInvocation'] = invocation
                    except (ValueError, OSError):
                        pass
                self.update(run, phase='model_error', isActive=False, modelError=str(error),
                            stageMessage='GPT API 修复未继续；请查看错误并显式重试')

    def retry_model(self, identifier, report_hash):
        with self.lock:
            run = self.run(identifier)
            if (run.get('repairMode') != 'automatic' or run.get('phase') != 'model_error'
                    or self.active() or report_hash != run.get('reportSha256')
                    or (run.get('responseRunId') and self._resumable_model_child(run) is None)):
                raise PortalError('仅当前已审批报告的模型错误可以显式重试，且不能有活动任务或子轮', 409)
            self.validate_approval(run)
            saved = self._saved_model_result(run)
            if saved is not None:
                child = self._link_model_child(run, saved)
                self._dispatch_model_child(run, child, saved['response'])
                return self.public_run(run)
            model = self.local_model if run.get('testMode') == portal_consistency.MODE else self.model
            if not model.public()['configured']:
                raise PortalError('请先配置本地模型后显式重试' if run.get('testMode') == portal_consistency.MODE else '请先配置 GPT API 密钥后显式重试', 409)
            previous = (run.get('modelAttempts') or [{}])[-1].get('id')
            attempt = self._claim_model_attempt(run)
            if previous and read(Path(run['output'])/'repair/model-handoff.json').get('source_batches'):
                attempt['resumeFrom'] = previous
                self.save()
            result = self.public_run(run)
            self._dispatch_model_generation(run, attempt)
            return result

    def response(self, identifier, response):
        with self.lock:
            parent = self.run(identifier)
            if parent.get('repairMode') != 'manual' or parent['phase'] != 'awaiting_model_response' or parent.get('responseRunId'):
                raise PortalError('当前轮次尚未审批或已经导入回复', 409)
            self.validate_approval(parent)
            if not isinstance(response, dict) or not isinstance(response.get('edits'), list) or not response['edits']:
                raise PortalError('需要包含非空 edits 的人工回复 JSON')
            child = self.new_run(self.project(parent['projectId']), parent['id'], link_parent=True, repairMode='manual')
            threading.Thread(target=self.execute, args=(child['id'], response), daemon=True).start()
            return self.public_run(child)

    def public_run(self, run):
        self.refresh_worker(run)
        result = dict(run)
        if not run.get('isActive') and run.get('phase') == 'awaiting_review' and run.get('reportSha256'):
            result['sourceDownloadUrl'] = f'/downloads/runs/{run["id"]}/source.zip?token={self.token}'
        result.setdefault('testMode', 'phone')
        result.update(canApprove=False, canImportResponse=False, canRetryModel=False)
        output = Path(run['output'])
        three = run.get('testMode') in (portal_three.MODE, portal_consistency.MODE)
        if three:
            integration = portal_consistency if run.get('testMode') == portal_consistency.MODE else portal_three
            try: result.update(integration.public_values(run))
            except (OSError, ValueError, TypeError, KeyError, AttributeError): pass
        report = output / 'native/report.json'
        if not three and report.is_file():
            try:
                actual = read(report)
                actions = actual.get('actions', [])
                result.update(checks=actual.get('checks', []), actionsCount=len(actions), lastAction=actions[-1] if actions else None,
                              reportUrl=f'/artifacts/{run["id"]}/native/report.html')
                screenshots = sorted((output / 'native').rglob('*.png'), key=lambda p: p.stat().st_mtime)
                if screenshots:
                    result['latestScreenshotUrl'] = f'/artifacts/{run["id"]}/native/' + screenshots[-1].relative_to(output / 'native').as_posix()
            except (ValueError, OSError): pass
        logs = []
        for path in [output / 'build.log', output / 'repair/build-command.json', output / 'device-worker.log', output / 'native.log', output / 'error.txt']:
            if path.is_file(): logs.append(path.read_text(encoding='utf-8', errors='replace')[-7000:])
        result['logTail'] = '\n'.join(logs)[-14000:]
        try:
            if run['phase'] == 'awaiting_review': self.valid_report(run); result['canApprove'] = True
            if run.get('repairMode') == 'manual' and run['phase'] == 'awaiting_model_response' and not run.get('responseRunId'): self.validate_approval(run); result['canImportResponse'] = True
            if run.get('repairMode') == 'automatic' and run['phase'] == 'model_error' and (not run.get('responseRunId') or self._resumable_model_child(run) is not None):
                self.validate_approval(run); result['canRetryModel'] = True
        except (PortalError, OSError, ValueError, KeyError):
            result['canApprove'] = result['canImportResponse'] = False
        result.update(self.visual_values(run))
        return result

    def archived(self):
        records = []
        for identifier, name, directory in [('original', '历史原版：6/8', 'harmony-joplin-baseline-20261019-v3'), ('candidate', '历史修复候选：8/8', 'harmony-joplin-retest-20261019-v1')]:
            folder = ROOT / 'out' / directory
            if (folder / 'report.json').is_file():
                report = read(folder / 'report.json')
                records.append(dict(id=identifier, name=name, reportUrl=f'/history/{identifier}/report.html', passed=sum(c.get('passed') is True for c in report.get('checks', [])), total=len(report.get('checks', []))))
        return records

    def state(self):
        with self.lock:
            active = self.active()
            from .portal_source import preflight
            projects = []
            for project in self.data['projects']:
                public = dict(project)
                if 'source' in project and 'preflight' not in public:
                    public['preflight'] = preflight(Path(project['source']))
                public['sourceDownloadUrl'] = f'/downloads/projects/{project["id"]}/source.zip?token={self.token}'
                projects.append(public)
            local = self.local_model.public()
            if self.local_model_error:
                local['settingsError'] = self.local_model_error
            return dict(csrfToken=self.token, scope=PORTAL_SCOPE, projects=projects, runs=[self.public_run(r) for r in self.data['runs']], archivedReports=self.archived(), activeRunId=active['id'] if active else None, model=self.model.public(), localModel=local, visualReviewSupported=True, visualRepairSupported=True, sourceBatchRepairSupported=True, consistencyExecutionModes=['sequential','parallel'])

    def source_download(self, kind, identifier):
        """Serve only source bound to an upload or a completed current report."""
        with self.lock:
            if kind == 'projects':
                project = self.project(identifier)
                source, expected = Path(project['source']), project['sourceHashes']
                folder = self.sources / project['id'] / 'exports'
            elif kind == 'runs':
                run = self.run(identifier)
                if run.get('isActive') or run.get('phase') != 'awaiting_review':
                    raise PortalError('当前轮次尚未完成，不能导出源码', 409)
                report_path = Path(run['output']) / ('consistency/report.json' if run.get('testMode') == portal_consistency.MODE else 'native/report.json')
                if not run.get('reportSha256') or sha(report_path) != run['reportSha256']:
                    raise PortalError('报告已变化，不能导出关联源码', 409)
                report = read(report_path)
                if run.get('testMode') == portal_consistency.MODE:
                    portal_consistency.validate_complete_report(report, report_path.parent, 1 if report['verdict'] == 'failed' else 0)
                source, expected = Path(report['source']), report['source_hashes']
                folder = Path(run['output']) / 'exports'
            else:
                raise PortalError('下载不存在', 404)
            if tree_hashes(source, IGNORED_SOURCE_NAMES) != expected:
                raise PortalError('源码已变化，不能下载与报告不一致的版本', 409)
            manifest = folder / 'export.json'
            if manifest.is_file():
                exported = read(manifest)
                target = folder / 'source.zip'
                if not target.is_file() or sha(target) != exported.get('sha256'):
                    raise PortalError('源码导出文件已变化，请保留现场排查', 409)
                return target
            from .portal_source import export_source
            folder.mkdir(parents=True, exist_ok=True)
            if (folder / 'source.zip').exists():
                raise PortalError('上次导出未完成，保留文件以便排查', 409)
            exported = export_source(source, folder / 'source.zip', expected)
            write(manifest, exported)
            return folder / 'source.zip'

    def artifact(self, route):
        parts = route.strip('/').split('/')
        if len(parts) < 3: raise PortalError('文件不存在', 404)
        if parts[0] == 'history':
            directories = {'original': 'harmony-joplin-baseline-20261019-v3', 'candidate': 'harmony-joplin-retest-20261019-v1'}
            if parts[1] not in directories: raise PortalError('文件不存在', 404)
            base = ROOT / 'out' / directories[parts[1]]
            relative = '/'.join(parts[2:])
        else:
            run = self.run(parts[1]); base = Path(run['output'])
            relative = '/'.join(parts[2:])
            if re.fullmatch(r'consistency-visual/v[a-f0-9]{16}/result\.json', relative):
                review_id = parts[3]
                if run.get('testMode') != portal_consistency.MODE or not any(
                        item.get('id') == review_id and item.get('phase') == 'completed'
                        for item in run.get('visualReviews', [])):
                    raise PortalError('视觉报告不存在', 404)
                target = (base / relative).resolve()
                if not target.is_relative_to(base.resolve()) or not target.is_file():
                    raise PortalError('视觉报告不存在', 404)
                from . import visual_consistency
                try:
                    visual_consistency.validate_saved(read(target), base / 'consistency/report.json', target.parent)
                except (ValueError, OSError, KeyError, TypeError) as error:
                    raise PortalError('视觉证据不再可核验', 409) from error
                return target
            if not (relative.startswith('native/') or (run.get('testMode') in (portal_three.MODE, portal_consistency.MODE) and relative.startswith(('three-device/', 'three-device-diagnostics/', 'consistency/', 'consistency-diagnostics/'))) or relative in ('repair/model-handoff.json', 'repair/acceptance.json', 'build.log', 'native.log', 'error.txt')):
                raise PortalError('文件不可访问', 404)
        target = (base / relative).resolve()
        if not target.is_relative_to(base.resolve()) or not target.is_file() or target.suffix.lower() not in ('.html', '.json', '.png', '.txt', '.log', '.diff'):
            raise PortalError('文件不可访问', 404)
        return target
