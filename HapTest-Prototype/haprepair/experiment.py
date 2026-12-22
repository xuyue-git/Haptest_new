"""One-shot paired model experiment. Failures are results, never hidden or hand-repaired."""
from __future__ import annotations

import csv
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
import time
import urllib.parse
import urllib.request

from .analysis import analyze, compare
from .browser import capture_web
from .evidence import read_json, timestamp, write_json
from .repair import apply_patchset, build_prompt, digest, failure_detail, make_patch, request_model, source_path
from .report import write_report

MODES = ('source-only', 'source-and-evidence')


def prepare_case(template: Path, config: dict, case: dict, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=False)
    for name in config['files']:
        source = source_path(template, name)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    for edit in case.get('setup_edits', []):
        target = source_path(destination, edit['path'])
        text = target.read_text(encoding='utf-8')
        if text.count(edit['old']) != 1:
            raise ValueError('Case setup must match exactly one source fragment')
        target.write_text(text.replace(edit['old'], edit['new'], 1), encoding='utf-8', newline='\n')
    if config.get('strip_comments'):
        for name in config['files']:
            if name.endswith('.css'):
                path = destination / name
                path.write_text(re.sub(r'/\*.*?\*/', '', path.read_text(encoding='utf-8'), flags=re.S), encoding='utf-8', newline='\n')
    return destination


def validate_proposal(source: Path, edits: list[dict], config: dict) -> dict:
    for edit in edits:
        if edit['path'] not in config['editable_files']:
            raise ValueError('Model edit is outside the experiment editable-file allowlist')
        # Only CSS in this pilot; no remote fetches or behavior changes from model output.
        if re.search(r'@import|url\s*\(|expression\s*\(', edit['new'], re.I):
            raise ValueError('External resources are outside this layout experiment')
    return make_patch(source, edits, 'real-model-experiment; isolated working copy', source_ranges=config.get('source_ranges'))


def summarize(trials: list[dict], modes: tuple[str, ...] = MODES) -> dict:
    result = {}
    for mode in modes:
        rows = [r for r in trials if r['mode'] == mode]
        usages = [r.get('model_usage') for r in rows]
        known = bool(rows) and all(u and isinstance(u.get('prompt_tokens'), int) and isinstance(u.get('completion_tokens'), int) for u in usages)
        result[mode] = {'total': len(rows), 'passed': sum(r['outcome'] == 'pass' for r in rows),
                        'outcomes': {k: sum(r['outcome'] == k for r in rows) for k in sorted({r['outcome'] for r in rows})},
                        'failure_kinds': {kind:sum(r.get('failure_kind') == kind for r in rows)
                                          for kind in sorted({r['failure_kind'] for r in rows if r.get('failure_kind')})},
                        'elapsed_seconds': round(sum(r.get('elapsed_seconds', 0) for r in rows), 3),
                        'tokens': sum(u['prompt_tokens'] + u['completion_tokens'] for u in usages) if known else None}
    return result


def model_identity() -> dict:
    provider = os.environ.get('HAPREPAIR_PROVIDER', 'openai-compatible')
    endpoint, model = os.environ.get('HAPREPAIR_API_URL', ''), os.environ.get('HAPREPAIR_MODEL', '')
    if not endpoint or not model:
        raise ValueError('Configure model first, or use Run-Experiment.ps1 for local Ollama')
    result = {'provider': provider, 'model': model, 'endpoint_host': urllib.parse.urlsplit(endpoint).hostname}
    if provider == 'ollama':
        parts = urllib.parse.urlsplit(endpoint)
        if parts.scheme != 'http' or parts.hostname not in ('127.0.0.1', 'localhost', '::1') or parts.username:
            raise ValueError('The unattended Ollama pilot requires a loopback http endpoint')
        base = urllib.parse.urlunsplit((parts.scheme, parts.netloc, '', '', ''))
        with urllib.request.urlopen(base + '/api/tags', timeout=5) as response:
            tags = json.load(response)
        matches = [x for x in tags.get('models', []) if x.get('name') == model or x.get('model') == model]
        if len(matches) != 1:
            raise ValueError('Configured local model is not installed')
        result['local_model'] = matches[0]
        with urllib.request.urlopen(base + '/api/version', timeout=5) as response:
            result['ollama'] = json.load(response)
    return result


def write_summary(output: Path, state: dict) -> None:
    state['summary'] = summarize(state['trials'], tuple(state['suite'].get('modes', MODES)))
    write_json(output / 'experiment.json', state)
    columns = ['case', 'mode', 'outcome', 'failure_stage', 'failure_kind', 'response_received',
               'elapsed_seconds', 'model_seconds', 'prompt_tokens', 'completion_tokens', 'reason']
    with (output / 'results.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in state['trials']:
            usage = row.get('model_usage') or {}
            writer.writerow({k: usage.get(k) if k.endswith('_tokens') else row.get(k, '') for k in columns})
    rows = []
    for trial in state['trials']:
        path = trial['relative_dir']
        color = 'pass' if trial['outcome'] == 'pass' else 'fail'
        detail = f'<a href="{escape(path)}/report.html">查看证据</a>' if (output / path / 'report.html').is_file() else f'<a href="{escape(path)}/trial.json">查看记录</a>'
        tokens = trial.get('model_usage') or {}
        token_text = f"{tokens.get('prompt_tokens', '?')} / {tokens.get('completion_tokens', '?')}"
        rows.append('<tr>' + ''.join(f'<td>{escape(str(v))}</td>' for v in (trial['case'], trial['mode']))
                    + f'<td class="{color}">{escape(trial["outcome"])} {escape(trial.get("failure_kind", ""))}</td><td>{trial["elapsed_seconds"]:.1f}s</td>'
                    + f'<td>{escape(token_text)}</td><td>{detail}</td></tr>')
    cards = ''.join(f'<article><h2>{escape(mode)}</h2><strong>{summary["passed"]} / {summary["total"]}</strong><p>通过 / 已完成试验</p>'
                    f'<small>tokens：{summary["tokens"] if summary["tokens"] is not None else "未完整取得"} · {summary["elapsed_seconds"]:.1f}s</small></article>'
                    for mode, summary in state['summary'].items())
    completed = len(state['trials'])
    page = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>HapTest · Real Model Experiment</title><style>
*{box-sizing:border-box}body{margin:0;background:#f1f4f5;color:#18323a;font:15px/1.7 "Microsoft YaHei",sans-serif}main{max-width:1140px;margin:auto;padding:40px 24px}
.tag{letter-spacing:2px;font-size:11px;color:#57838b}h1{font-size:34px;margin:8px 0}.muted{color:#617981}.cards{display:flex;gap:20px;margin:30px 0}.cards article{flex:1;background:#173e46;color:white;padding:24px;border-radius:14px}
h2{font-size:16px;margin:0 0 12px}strong{font-size:42px}.cards p{margin:0 0 8px}.notice{padding:20px;background:#fff4dc;border-left:4px solid #c5a253;border-radius:4px}table{background:white;width:100%;border-collapse:collapse;margin:26px 0}
td,th{padding:14px;text-align:left;border-bottom:1px solid #dce5e8;font-size:13px}a{color:#19657a}.pass{color:#187047;font-weight:bold}.fail{color:#a54328;font-weight:bold}code{background:#e2e9ec;padding:3px 6px;border-radius:4px}li{margin:8px 0}
@media(max-width:700px){.cards{display:block}.cards article{margin-bottom:12px}table{display:block;overflow:auto}h1{font-size:26px}}
</style><main><div class="tag">HAPTEST RESEARCH / REAL LOCAL MODEL</div><h1>真实模型修复对照实验</h1>'''
    page += f'<p class="muted">模型：{escape(state["model"]["model"])} · {escape(state["status"])} · {completed}/{state["expected_trials"]} 次试验 · {escape(state["started_at"])}</p>'
    page += ('<div class="notice">真实本地模型生成答案，原始回答与失败均保留。'
             + escape(state['suite'].get('limitations',
                 '受控样例不能证明普遍优越性；浏览器视口不是鸿蒙或 Android 设备验收。'))
             + '</div>')
    page += '<div class="cards">' + cards + '</div><table><thead><tr><th>案例</th><th>输入条件</th><th>结果</th><th>总耗时</th><th>输入 / 输出 tokens</th><th>详情</th></tr></thead><tbody>' + ''.join(rows) + '</tbody></table>'
    page += '<h2>如何判定通过</h2><ul><li>模型输出可解析，精确补丁匹配源码且只修改授权文件。</li><li>所有配置视口均无检测候选、JS 错误或内容丢失。</li><li>配置的功能检查全部通过。</li><li>每个条件仅一次模型尝试，参数相同；无人工改答案，无规则补丁补救。</li></ul>'
    cost_note = ('使用本机算力，未调用收费云模型；电力和硬件成本未计量。' if state['model']['provider'] == 'ollama'
                 else '已调用配置的模型供应商；费用应按实际 token 与供应商账单核对。')
    page += '<p><a href="experiment.json">完整元数据</a> · <a href="results.csv">结果 CSV</a></p><p class="muted">' + cost_note + ' 本实验不包含 HapTest 设备验证。</p></main></html>'
    (output / 'report.html').write_text(page, encoding='utf-8')


def experiment(suite_path: Path, output: Path) -> dict:
    config = read_json(suite_path)
    if config.get('schema') != 1 or not config.get('cases'):
        raise ValueError('Expected experiment suite schema=1 with cases')
    if any(not re.fullmatch(r'[a-z0-9-]+', c['id']) for c in config['cases']) or len({c['id'] for c in config['cases']}) != len(config['cases']):
        raise ValueError('Case IDs must be unique simple slugs')
    modes = tuple(config.get('modes', MODES))
    if not modes or len(set(modes)) != len(modes) or any(mode not in (*MODES, 'source-and-diagnosis') for mode in modes):
        raise ValueError('Unknown or duplicate experiment mode')
    if output.exists() and any(output.iterdir()):
        raise ValueError('Experiment output must be empty; previous trials are never overwritten')
    identity = model_identity()
    output.mkdir(parents=True, exist_ok=True)
    template = (suite_path.resolve().parent / config['template']).resolve()
    if not template.is_relative_to(suite_path.resolve().parent):
        raise ValueError('Template must be inside suite directory')
    state = {'schema': 1, 'suite': config, 'started_at': timestamp(), 'model': identity, 'status': 'running',
             'expected_trials': len(config['cases']) * len(modes), 'trials': [],
             'design': 'One attempt per case/condition. Cases in each suite share one template; results are exploratory.',
             'validation': 'real-model + real-browser; not HarmonyOS/Android device validation'}
    state['runner_sha256'] = {p.name: digest(p.read_bytes()) for p in Path(__file__).parent.iterdir() if p.suffix in ('.py', '.js')}
    write_summary(output, state)
    for index, case in enumerate(config['cases']):
        case_dir = output / case['id']
        pristine = prepare_case(template, config, case, case_dir / 'pristine')
        baseline, baseline_analyses = {}, []
        for width, height in config['viewports']:
            folder = case_dir / f'before-{width}'
            evidence = capture_web((pristine / config['entry']).as_uri(), folder, case['id'], width, height)
            analysis = analyze(evidence, pristine)
            write_json(folder / 'analysis.json', analysis)
            baseline[width] = evidence
            baseline_analyses.append(analysis)
        kinds = {i['kind'] for i in baseline_analyses[0]['issues']}
        if kinds != set(case['expected_kinds']) or baseline_analyses[-1]['issues']:
            state['status'] = 'invalid-fixture'
            state['fixture_error'] = {'case': case['id'], 'observed_kinds': sorted(kinds)}
            write_summary(output, state)
            raise ValueError('Fixture differs from declared defects; experiment stopped before scoring')
        order = modes if index % 2 == 0 else tuple(reversed(modes))
        for mode in order:
            started = time.monotonic()
            trial_dir = case_dir / mode
            working = prepare_case(pristine, dict(config, strip_comments=False), {'setup_edits': []}, trial_dir / 'source')
            trial = {'case': case['id'], 'mode': mode, 'outcome': 'running', 'relative_dir': trial_dir.relative_to(output).as_posix(),
                     'model_usage': None, 'started_at': timestamp(), 'source_hashes': {n: digest((working/n).read_bytes()) for n in config['files']}}
            print(f"MODEL {case['id']} / {mode}", flush=True)
            stage = 'model-error'
            try:
                report = {'scenario': case['id'], 'viewports': baseline_analyses}
                if config.get('evidence_format') == 'compact-cssom-v2':
                    report = {'scenario': case['id'], 'viewports': [
                        {'viewport': a['viewport'], 'issues': [{k: i[k] for k in
                            ('kind', 'node', 'text', 'rect', 'computed_style', 'matched_rules', 'metrics', 'occluder_evidence', 'ancestor_evidence') if k in i}
                            for i in a['issues']]} for a in baseline_analyses],
                            'interpretation': 'computed_style is measured; matched_rules are matching active CSS in source order, not a complete cascade resolution.'}
                prompt = build_prompt(working, config['files'], report, mode, source_ranges=config.get('source_ranges'))
                if mode == 'source-and-diagnosis':
                    write_json(trial_dir/'diagnosis.json',json.loads(prompt['messages'][1]['content'])['diagnosis'])
                expectations=config.get('task_expectations',
                    'Keep all content, labels and behavior; save button, reminder and meal title must remain fully inside both 390x844 and 820x900 viewports.')
                prompt['messages'][0]['content'] += (' For this layout experiment, edit only ' + ', '.join(config['editable_files'])
                    + '. ' + expectations + ' Return unique exact old fragments including selector context when needed. Do not add external resources.')
                write_json(trial_dir / 'prompt.json', prompt)
                response = request_model(prompt, trial_dir / 'model-response.json')
                write_json(trial_dir / 'model-result.json', response)
                trial.update(model_usage=response['usage'], model_seconds=response['elapsed_seconds'], generation=response['generation'])
                edits = response['answer']['edits']
                if not edits:
                    trial.update(outcome='no-proposal', reason=response['answer'].get('rationale', ''))
                else:
                    stage = 'invalid-patch'
                    for name, expected in trial['source_hashes'].items():
                        if digest((working/name).read_bytes()) != expected:
                            raise ValueError('Source changed during model request')
                    patch = validate_proposal(working, edits, config)
                    patch['origin'] = f"real-model:{identity['model']}; {mode}; one attempt"
                    write_json(trial_dir / 'candidate.patch.json', patch)
                    (trial_dir / 'candidate.diff').write_text(patch['diff'], encoding='utf-8')
                    apply_patchset(working, patch)
                    stage = 'regression-error'
                    runs, comparisons, passed = [], [], True
                    for viewport_index, (width, height) in enumerate(config['viewports']):
                        folder = trial_dir / f'after-{width}'
                        evidence = capture_web((working / config['entry']).as_uri(), folder, case['id'], width, height,
                                               checks=config['checks'])
                        analysis = analyze(evidence, working)
                        write_json(folder / 'analysis.json', analysis)
                        delta = compare(baseline[width], evidence)
                        delta['label'] = f'{width}px regression'
                        checks_pass = bool(evidence['checks']) and all(c['passed'] for c in evidence['checks'])
                        viewport_pass = not analysis['issues'] and not evidence['page_errors'] and checks_pass and not any(
                            delta[k] for k in ('unverifiable', 'text_changes', 'removed_id_nodes', 'unsupported'))
                        delta['passed'] = viewport_pass
                        comparisons.append(delta)
                        passed = passed and viewport_pass
                        runs.extend([dict(label=f'Before {width}px', evidence=baseline[width], analysis=baseline_analyses[viewport_index],
                                          screenshot=case_dir / f'before-{width}/screenshot.png'),
                                     dict(label=f'After {width}px', evidence=evidence, analysis=analysis, screenshot=folder/'screenshot.png')])
                    trial.update(outcome='pass' if passed else 'regression-failed', comparisons=comparisons,
                                 reason='' if passed else 'Inspect per-viewport candidates, preserved content and functional assertions.')
                    write_report(trial_dir, runs, comparisons, patch, f'{case["id"]} / {mode} / {identity["model"]}')
            except Exception as error:
                raw_path = trial_dir / 'model-response.json'
                trial.update(outcome=stage, reason=f'{type(error).__name__}: {error}',
                             **failure_detail(error,stage,raw_path.is_file()))
                if raw_path.exists() and trial['model_usage'] is None:
                    try:
                        raw = read_json(raw_path)
                        trial['model_usage'] = ({'prompt_tokens': raw.get('prompt_eval_count'), 'completion_tokens': raw.get('eval_count')}
                                                if identity['provider'] == 'ollama' else raw.get('usage'))
                    except (ValueError,AttributeError):
                        pass
            trial['response_received']=(trial_dir/'model-response.json').is_file()
            trial['elapsed_seconds'] = round(time.monotonic() - started, 3)
            write_json(trial_dir / 'trial.json', trial)
            state['trials'].append(trial)
            write_summary(output, state)
            print(f"RESULT {case['id']} / {mode}: {trial['outcome']} ({trial['elapsed_seconds']}s)", flush=True)
    state.update(status='complete', completed_at=timestamp())
    write_summary(output, state)
    return state
