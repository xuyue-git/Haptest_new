"""Trusted local manifest -> isolated source -> reviewed patch -> build/install/retest."""
from __future__ import annotations

import html
import copy
import json
import os
from pathlib import Path
import re
import shutil
import time

from .analysis import analyze, compare
from .browser import capture_web
from .crossplatform import compare_platforms
from .devices import capture_device, run_command
from .evidence import read_json, timestamp, write_json
from .repair import apply_patchset, build_prompt, digest, make_patch, request_model, source_path

IGNORED_SOURCE_NAMES = {'.git', '.haprepair-backups', '__pycache__', 'node_modules', 'oh_modules',
                        '.hvigor', '.gradle', '.idea', 'build', 'target', 'out', '.runtime'}


def regression_status(before: dict, after: dict) -> dict:
    result = compare(before, after)
    def definitions(ev):
        return [{k:v for k,v in c.items() if k not in ('passed', 'error')} for c in ev.get('checks', [])]
    comparable = (result['same_viewport'] and before['producer'] == after['producer']
                  and bool(before.get('actions_sha256')) and before.get('actions_sha256') == after.get('actions_sha256')
                  and bool(before.get('state_token')) and before.get('state_token') == after.get('state_token')
                  and definitions(before) == definitions(after))
    failed = any(result[k] for k in ('new', 'persistent', 'text_changes', 'removed_id_nodes')) or after.get('page_errors')
    checks = after.get('checks', [])
    failed = failed or any(c.get('passed') is not True for c in checks)
    incomplete = not comparable or not checks or result['unsupported'] or result['unverifiable']
    result['status'] = 'failed' if failed else ('incomplete' if incomplete else 'passed')
    return result


def within(root: Path, name: str) -> Path:
    path = (root/name).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise ValueError('Manifest path must stay inside work copy')
    return path


def validate(config: dict) -> None:
    timeout=config.get('model_timeout_seconds',300)
    if type(timeout) is not int or not 60 <= timeout <= 1200:
        raise ValueError('Model timeout must be an integer from 60 to 1200 seconds')
    if not config.get('scenario') or not config.get('state_token') or not config.get('files'):
        raise ValueError('Manifest needs scenario, state_token and source file allowlist')
    editable = config.get('editable_files', config['files'])
    if not isinstance(editable, list) or not editable or not set(editable).issubset(config['files']):
        raise ValueError('Editable files must be a nonempty subset of supplied source files')
    targets = config.get('targets', [])
    if not targets or len({t['id'] for t in targets}) != len(targets):
        raise ValueError('Manifest needs nonempty unique targets')
    for target in targets:
        if not re.fullmatch(r'[A-Za-z0-9_-]+', target['id']) or target.get('platform') not in ('web', 'android', 'harmony'):
            raise ValueError('Invalid target id/platform')
        if not target.get('checks'):
            raise ValueError('Every target requires functional assertions')
        if target['platform'] != 'web' and (not target.get('build') or not target.get('install') or not target.get('setup')):
            raise ValueError('Native pipeline requires explicit build, install and deterministic setup commands')
        if target.get('install') and not target.get('build'):
            raise ValueError('Install requires a fresh build artifact')
        commands = target.get('pre_build',[]) + target.get('setup', []) + [target[k] for k in ('build','install') if target.get(k)]
        for command in commands:
            argv = command.get('argv')
            if not isinstance(argv, list) or not argv or not all(isinstance(v, str) and v for v in argv):
                raise ValueError('Build/install/setup commands must be explicit argument arrays')
        if target.get('build') and not target['build'].get('artifact'):
            raise ValueError('Build needs an artifact path for freshness verification')
    if config.get('mapping') and len(targets) != 2:
        raise ValueError('Cross-platform mapping requires exactly two targets')


def copy_source(source: Path, destination: Path) -> None:
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError('Output must be outside source directory')
    # Do not follow source junctions/symlinks into unrelated user directories.
    for folder, directories, files in os.walk(source, followlinks=False):
        directories[:] = [name for name in directories if name not in IGNORED_SOURCE_NAMES]
        for name in directories + files:
            path = Path(folder)/name
            is_junction = bool(getattr(path.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400)
            if path.is_symlink() or is_junction:
                raise ValueError(f'Source links are not copied: {path}')
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns(*IGNORED_SOURCE_NAMES))


def tree_hashes(root: Path, ignored_names: set[str] = frozenset()) -> dict:
    hashes = {}
    for folder, directories, files in os.walk(root, followlinks=False):
        directories[:] = [name for name in directories if name not in ignored_names]
        for name in directories + [name for name in files if name not in ignored_names]:
            path = Path(folder)/name
            if path.is_symlink() or bool(getattr(path.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400):
                raise ValueError('Source links are not allowed')
            if path.is_file():
                hashes[path.relative_to(root).as_posix()] = digest(path.read_bytes())
    return dict(sorted(hashes.items()))


def deploy(target: dict, work: Path, output: Path) -> None:
    for index,command in enumerate(target.get('pre_build',[])):
        args=[value.replace('{source}',str(work)) for value in command['argv']]
        raw=run_command(args,work,output/f'pre-build-{index:02}.json',command.get('timeout',120))
        if command.get('success_contains') and command['success_contains'] not in raw.decode('utf-8','replace'):
            raise RuntimeError('Pre-build success marker not observed')
    artifact = None
    if target.get('build'):
        command = target['build']
        artifact = within(work, command['artifact'])
        # Stale output is removed only in the isolated work copy, never original project.
        if artifact.exists():
            if not artifact.is_file():
                raise ValueError('Build artifact must be a file')
            artifact.unlink()
        args = [v.replace('{source}', str(work)) for v in command['argv']]
        run_command(args, work, output/'build.json', command.get('timeout', 600))
        if not artifact.is_file() or artifact.stat().st_size == 0:
            raise ValueError('Build did not create a fresh nonempty artifact')
        write_json(output/'artifact.json', {'path': str(artifact), 'sha256': digest(artifact.read_bytes())})
    if target.get('install'):
        command = target['install']
        args = [v.replace('{source}', str(work)).replace('{artifact}', str(artifact)) for v in command['argv']]
        raw = run_command(args, work, output/'install.json', command.get('timeout', 180))
        # HDC may report failure in stdout despite a successful process status.
        if re.search(rb'(?i)\b(failure|failed|error)\b|\[fail\]', raw):
            raise RuntimeError('Installer reported failure; see install.json')
    for i, command in enumerate(target.get('setup', [])):
        args = [v.replace('{source}', str(work)) for v in command['argv']]
        raw = run_command(args, work, output/f'setup-{i:02}.json', command.get('timeout', 120))
        if re.search(rb'(?im)^\s*(?:error:|\[fail\]|failure)|\bstart failed\b', raw):
            raise RuntimeError('Setup reported failure despite zero exit status')
        if command.get('success_contains') and command['success_contains'] not in raw.decode('utf-8', 'replace'):
            raise RuntimeError('Setup success marker not observed')


def collect(target: dict, work: Path, output: Path, config: dict) -> dict:
    if target['platform'] == 'web':
        entry = within(work, target['entry'])
        if not entry.is_file():
            raise ValueError('Web entry does not exist in source copy')
        ev = capture_web(entry.as_uri(), output, config['scenario'], target.get('width', 390), target.get('height', 844),
                         target.get('actions', []), target['checks'], target.get('channel', 'chrome'))
        ev['state_token'] = config['state_token']
        write_json(output/'evidence.json', ev)
        return ev
    target = copy.deepcopy(target)
    if (target.get('webview') or {}).get('verify_loaded_styles'):
        expectations = []
        for name in config.get('verification_files',config['files']):
            path = source_path(work,name)
            raw = path.read_bytes()
            if path.suffix == '.css':
                if '/static/' not in name:
                    raise ValueError('Loaded stylesheet verification needs its /static/ resource path')
                expectations.append({'source':name,'source_sha256':digest(raw),
                                     'path':'/'+name.split('/static/',1)[1], 'content':raw.decode('utf-8')})
            elif name == target['webview'].get('source_document'):
                styles = re.findall(r'<style\b[^>]*>(.*?)</style>',raw.decode('utf-8'),re.S|re.I)
                expectations += [{'source':name,'source_sha256':digest(raw),'path':None,'inline_index':index,
                                  'content':content} for index,content in enumerate(styles)]
        if not expectations:
            raise ValueError('No source styles supplied for deployment verification')
        target['webview']['expected_stylesheets'] = expectations
    return capture_device(target, output, config['scenario'], config['state_token'])


def report(output: Path, result: dict) -> None:
    write_json(output/'run.json', result)
    body = html.escape(json.dumps(result, ensure_ascii=False, indent=2))
    links = ''.join(f'<li><a href="{p.relative_to(output).as_posix()}">{html.escape(p.relative_to(output).as_posix())}</a></li>'
                    for p in sorted(output.glob('captures/*/evidence.json')))
    (output/'report.html').write_text('<!doctype html><meta charset="utf-8"><title>HapTest pipeline</title>'
        '<style>body{font:16px system-ui;max-width:1100px;margin:32px auto;padding:20px;background:#f3f7fc}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:white;padding:24px;border-radius:12px}</style>'
        '<h1>HapTest pipeline — '+html.escape(result['status'])+'</h1><ul>'+links+'</ul><pre>'+body+'</pre>', encoding='utf-8')


def export_repair_prompts(config: dict, work: Path, output: Path, evidence_report: dict) -> None:
    for prompt_file, mode in (('prompt.json', 'source-and-evidence'),
                              ('prompt-localized.json', 'source-and-diagnosis')):
        prompt = build_prompt(work, config['files'], evidence_report, mode, source_ranges=config.get('source_ranges'))
        prompt['messages'][0]['content'] += (' Edit only: ' + ', '.join(config.get('editable_files', config['files']))
                                             + '. Other supplied files are read-only context.')
        write_json(output/prompt_file, prompt)


def execute(config: dict, work: Path, output: Path, baseline: Path | None = None, *, export_prompts: bool = True) -> dict:
    result = {'schema':1, 'started_at':timestamp(), 'status':'running', 'targets':{},
              'validation_scope':'native-device' if any(t['platform'] != 'web' for t in config['targets']) else 'browser-only',
              'note':'Pipeline execution does not establish model repair effectiveness.'}
    captures = []
    try:
        for target in config['targets']:
            name = target['id']
            deploy(target, work, output/'commands'/name)
            ev = collect(target, work, output/'captures'/name, config)
            if target.get('expected_viewport') and ev['viewport'] != target['expected_viewport']:
                raise ValueError(f'Actual viewport {ev["viewport"]} does not match configured condition {target["expected_viewport"]}')
            write_json(output/'captures'/name/'evidence.json', ev)
            captures.append(ev)
            analysis = analyze(ev, work)
            write_json(output/'captures'/name/'analysis.json', analysis)
            item = {'analysis': analysis, 'checks':ev.get('checks', [])}
            if baseline:
                before = read_json(baseline/'captures'/name/'evidence.json')
                item['regression'] = regression_status(before, ev)
            result['targets'][name] = item
        if config.get('mapping'):
            result['cross_platform'] = compare_platforms(captures[0], captures[1], config['mapping'])
            write_json(output/'cross-platform.json', result['cross_platform'])
        if baseline:
            statuses = [t['regression']['status'] for t in result['targets'].values()]
            cross = result.get('cross_platform', {}).get('verdict')
            result['status'] = ('failed' if 'failed' in statuses or cross == 'differences-found' else
                                'incomplete' if 'incomplete' in statuses or cross == 'incomplete' else 'passed')
        else:
            result['status'] = 'baseline-collected'
            evidence_report = {'schema':1, 'scenario':config['scenario'], 'targets':result['targets'],
                               'cross_platform':result.get('cross_platform')}
            write_json(output/'repair-evidence.json', evidence_report)
            if export_prompts:
                export_repair_prompts(config, work, output, evidence_report)
    except Exception as error:
        result.update(status='failed', error=f'{type(error).__name__}: {error}')
    report(output, result)
    return result


def prepare(manifest: Path, output: Path, *, export_prompts: bool = True) -> dict:
    config = read_json(manifest)
    validate(config)
    source = (manifest.resolve().parent/config['source']).resolve()
    if not source.is_dir():
        raise ValueError('Source directory missing')
    if output.exists():
        raise ValueError('Choose a new output directory')
    for name in config['files']:
        source_path(source, name)
    output = output.resolve()
    copy_source(source, output/'pristine')
    copy_source(source, output/'work')
    write_json(output/'manifest.json', config)
    integrity = {'manifest_sha256':digest((output/'manifest.json').read_bytes()),
                 'source_hashes':tree_hashes(output/'pristine')}
    result = execute(config, output/'work', output, export_prompts=export_prompts)
    integrity['evidence_hashes'] = {str(p.relative_to(output).as_posix()):digest(p.read_bytes())
                                  for p in output.glob('captures/*/evidence.json')}
    write_json(output/'integrity.json', integrity)
    return result


def verify(baseline: Path, patch_file: Path, reviewed_sha256: str | None, output: Path) -> dict:
    raw = patch_file.read_bytes()
    patch_sha256 = digest(raw)
    if reviewed_sha256 is not None and patch_sha256 != reviewed_sha256.lower():
        raise ValueError('Reviewed patch SHA-256 does not match; no changes made')
    if output.exists():
        raise ValueError('Choose a new output directory')
    if read_json(baseline/'run.json')['status'] != 'baseline-collected':
        raise ValueError('A successfully collected baseline is required')
    config = read_json(baseline/'manifest.json')
    integrity = read_json(baseline/'integrity.json')
    if digest((baseline/'manifest.json').read_bytes()) != integrity['manifest_sha256']:
        raise ValueError('Baseline manifest changed')
    validate(config)
    patch = json.loads(raw)
    if any(f['path'] not in config.get('editable_files', config['files']) for f in patch['files']):
        raise ValueError('Patch edits outside manifest allowlist')
    if tree_hashes(baseline/'pristine') != integrity['source_hashes']:
        raise ValueError('Baseline source tree changed')
    if config.get('source_ranges'):
        rebuilt = make_patch(baseline/'pristine',patch.get('edits',[]),'range-verification',
                             source_ranges=config['source_ranges'])
        if rebuilt['files'] != patch['files']:
            raise ValueError('Patch content does not match the declared, range-checked edits')
    for name, expected in integrity.get('evidence_hashes', {}).items():
        if digest(within(baseline, name).read_bytes()) != expected:
            raise ValueError('Baseline evidence changed')
    output = output.resolve()
    copy_source(baseline/'pristine', output/'work')
    write_json(output/'review.json', {'patch_sha256': patch_sha256,
               'mode': 'human-reviewed' if reviewed_sha256 is not None else 'autonomous-candidate',
               'recorded_at': timestamp(), 'origin': patch.get('origin')})
    write_json(output/'candidate.patch.json', patch)
    try:
        apply_patchset(output/'work', patch)
    except Exception as error:
        result = {'status':'failed', 'stage':'apply', 'error':str(error)}
        report(output, result)
        return result
    return execute(config, output/'work', output, baseline)


def auto_repair(manifest: Path, output: Path, *, mode: str = 'source-and-diagnosis',
                attempts: int = 2, write_back: bool = False) -> dict:
    """Collect with HapTest, ask a model, patch copies and retest without manual editing."""
    if mode not in ('source-and-evidence', 'source-and-diagnosis') or not 1 <= attempts <= 5:
        raise ValueError('Choose a supported evidence mode and 1..5 attempts')
    if output.exists():
        raise ValueError('Choose a new output directory')
    output = output.resolve()
    output.mkdir(parents=True)
    result = {'schema': 1, 'status': 'running', 'started_at': timestamp(),
              'mode': mode, 'attempt_limit': attempts, 'write_back': write_back, 'attempts': []}
    result['implementation_sha256'] = {path.name:digest(path.read_bytes())
                                       for path in Path(__file__).parent.iterdir() if path.suffix in ('.py','.js')}
    try:
        baseline = output/'baseline'
        initial = prepare(manifest, baseline, export_prompts=False)
        result['baseline_status'] = initial['status']
        if initial['status'] != 'baseline-collected':
            result.update(status='failed', stage='baseline', error=initial.get('error'))
            return result
        observed = any(item['analysis']['issues'] or
                       any(check.get('passed') is not True for check in item['checks'])
                       for item in initial['targets'].values())
        observed = observed or initial.get('cross_platform', {}).get('verdict') == 'differences-found'
        if not observed:
            incomplete = (any(item['analysis']['verdict'] == 'incomplete' for item in initial['targets'].values())
                          or initial.get('cross_platform', {}).get('verdict') == 'incomplete')
            result.update(status='incomplete' if incomplete else 'no-observed-issue', stage='detection')
            return result
        config = read_json(baseline/'manifest.json')
        result['model_timeout_seconds'] = config.get('model_timeout_seconds',300)
        pristine = baseline/'pristine'
        result['stage'] = 'prompt'
        export_repair_prompts(config, baseline/'work', baseline, read_json(baseline/'repair-evidence.json'))
        prompt_name = 'prompt-localized.json' if mode == 'source-and-diagnosis' else 'prompt.json'
        if mode == 'source-and-diagnosis':
            localized = read_json(baseline/prompt_name)
            findings = json.loads(localized['messages'][1]['content'])['diagnosis']['findings']
            if not findings or any(not finding['source_candidates'] for finding in findings):
                result.update(status='incomplete', stage='diagnosis',
                              error='Grounded diagnosis is unavailable; requested condition retained, no model request.')
                return result
        feedback = None
        for number in range(1, attempts + 1):
            folder = output/f'attempt-{number:02}'
            folder.mkdir()
            attempt = {'number': number, 'status': 'running'}
            result['attempts'].append(attempt)
            try:
                prompt = read_json(baseline/prompt_name)
                if feedback:
                    prompt['messages'].append({'role': 'user', 'content': json.dumps({
                        'previous_attempt_failed': feedback,
                        'instruction': 'Propose a fresh complete patch against the original supplied files; do not repeat the failed edit.'},
                        ensure_ascii=False)})
                write_json(folder/'prompt.json', prompt)
                response = request_model(prompt, folder/'model-response.json', timeout_seconds=result['model_timeout_seconds'])
                write_json(folder/'model-result.json', response)
                attempt['model'] = response.get('model')
                edits = response['answer'].get('edits', [])
                if not edits:
                    attempt.update(status='no-proposal', reason=response['answer'].get('rationale', ''))
                    break
                if any(edit.get('path') not in config.get('editable_files', config['files']) for edit in edits):
                    raise ValueError('Model edit is outside the source allowlist')
                for name, expected in prompt['source_hashes'].items():
                    if digest(source_path(pristine, name).read_bytes()) != expected:
                        raise ValueError('Baseline source changed during model request')
                patch = make_patch(pristine, edits, f'autonomous-model:{response.get("model", "unknown")}; {mode}',
                                   source_ranges=prompt.get('source_ranges'))
                patch_file = folder/'candidate.patch.json'
                write_json(patch_file, patch)
                (folder/'candidate.diff').write_text(patch['diff'], encoding='utf-8')
                retest = verify(baseline, patch_file, None, folder/'regression')
                attempt['regression_status'] = retest['status']
                if retest['status'] == 'passed':
                    if write_back:
                        try:
                            source = (manifest.resolve().parent/config['source']).resolve()
                            integrity = read_json(baseline/'integrity.json')
                            if tree_hashes(source, IGNORED_SOURCE_NAMES) != integrity['source_hashes']:
                                raise ValueError('Original source changed since baseline; refusing write-back')
                            apply_patchset(source, patch)
                            result['written_source'] = str(source)
                        except Exception as error:
                            attempt.update(status='write-back-failed', reason=f'{type(error).__name__}: {error}')
                            result.update(status='failed', stage='write-back', error=attempt['reason'])
                            break
                    attempt['status'] = 'passed'
                    result.update(status='repaired', stage='regression',
                                  patch=str(patch_file), repaired_copy=str(folder/'regression'/'work'))
                    break
                attempt.update(status='regression-failed', reason=retest.get('error', 'Regression did not pass.'))
                feedback = {'diff': patch['diff'][:8000], 'status': retest['status'],
                            'targets': {key: {'regression': {field: value.get('regression', {}).get(field)
                                                            for field in ('status', 'new', 'persistent', 'unverifiable',
                                                                          'removed_id_nodes', 'text_changes', 'unsupported')},
                                              'issues': [{field: issue.get(field) for field in
                                                          ('kind', 'node', 'rect', 'observation')}
                                                         for issue in value['analysis'].get('issues', [])[:5]],
                                              'failed_checks': [check for check in value.get('checks', [])
                                                                if check.get('passed') is not True][:5]}
                                        for key, value in retest.get('targets', {}).items()}}
            except Exception as error:
                attempt.update(status='error', reason=f'{type(error).__name__}: {error}')
                feedback = {'error': attempt['reason']}
        if result['status'] == 'running':
            result.update(status='unrepaired', stage='model-or-regression')
        return result
    except Exception as error:
        result.update(status='failed', error=f'{type(error).__name__}: {error}')
        return result
    finally:
        result['completed_at'] = timestamp()
        report(output, result)
