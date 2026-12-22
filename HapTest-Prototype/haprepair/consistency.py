"""Business oracles and an escaped report; equal observations alone never pass."""
from __future__ import annotations

from collections import Counter
from html import escape
import json
from pathlib import Path
from urllib.parse import quote

PROFILES = ('phone', 'tablet', 'desktop')


def _status(check: dict | None, run: dict | None) -> str:
    if check is None:
        return 'error' if run and run.get('error') else 'missing'
    status = check.get('status')
    if check.get('error') or status == 'error':
        return 'error'
    if status == 'unsupported':
        return 'unsupported' if check.get('passed') is None else 'error'
    if check.get('passed') is True:
        return 'passed'
    if check.get('passed') is False:
        return 'failed'
    return 'missing'


def summarize(runs: list[dict], required_profiles: tuple[str, ...] = PROFILES,
              required_checks: tuple[str, ...] | None = None) -> dict:
    if not required_profiles or len(set(required_profiles)) != len(required_profiles):
        raise ValueError('Unique required profiles are necessary')
    by_profile: dict[str, dict] = {}
    observations: dict[str, dict] = {}
    for run in runs:
        name = run['profile']
        if name in by_profile or name not in required_profiles:
            raise ValueError('Duplicate or unexpected profile: ' + name)
        by_profile[name] = run
        indexed = {}
        for check in run.get('checks', []):
            if not check.get('id') or check['id'] in indexed:
                raise ValueError('Missing or duplicate check ID')
            indexed[check['id']] = check
        observations[name] = indexed
    check_ids = list(required_checks) if required_checks is not None else sorted({
        key for checks in observations.values() for key in checks})
    if len(set(check_ids)) != len(check_ids):
        raise ValueError('Duplicate required check ID')
    rows, counts = [], Counter()
    for check_id in check_ids:
        checks = {name: observations.get(name, {}).get(check_id) for name in required_profiles}
        statuses = {name: _status(checks[name], by_profile.get(name)) for name in required_profiles}
        counts.update(statuses.values())
        values = list(statuses.values())
        if all(value == 'failed' for value in values):
            classification = 'common-failure'
        elif 'failed' in values and any(value not in ('failed', 'passed') for value in values):
            classification = 'observed-failure'
        elif 'failed' in values:
            classification = 'profile-failure'
        elif 'error' in values:
            classification = 'infrastructure-error'
        elif any(value != 'passed' for value in values):
            classification = 'incomplete'
        elif any('semantic' not in check for check in checks.values()):
            classification = 'incomplete'
        else:
            serialized = {json.dumps(check['semantic'], sort_keys=True, ensure_ascii=False)
                          for check in checks.values()}
            classification = 'semantic-difference' if len(serialized) > 1 else 'pass'
        rows.append({'id': check_id, 'classification': classification,
                     'statuses': statuses, 'observations': checks})
    failed = any(row['classification'] in ('common-failure', 'profile-failure', 'semantic-difference', 'observed-failure')
                 for row in rows)
    complete = (bool(rows) and all(row['classification'] == 'pass' for row in rows)
                and not any(run.get('error') for run in runs))
    return {'schema': 1, 'verdict': 'failed' if failed else ('passed' if complete else 'incomplete'),
            'profiles': list(required_profiles), 'rows': rows, 'runs': runs,
            'counts': {name: counts[name] for name in ('passed', 'failed', 'error', 'missing', 'unsupported')},
            'scope': 'Browser configuration pilot; actual hardware and unexecuted features are unverified.',
            'counting': 'Rows are test requirements, not independent application defects or root causes.'}


def write_report(output: Path, result: dict) -> Path:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / 'report.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    def encoded(value: object) -> str:
        return escape(json.dumps(value, ensure_ascii=False, indent=2))

    def local_link(value: object, label: str) -> str:
        if not isinstance(value, str) or not value:
            return ''
        target = (output / value).resolve()
        if not target.is_relative_to(output) or not target.is_file():
            return ''
        relative = target.relative_to(output).as_posix()
        return '<a href="' + quote(relative, safe='/') + '">' + escape(label) + '</a> '

    labels = {'phone': '手机配置', 'tablet': '平板配置', 'desktop': '电脑配置'}
    statuses = {'passed': '通过', 'failed': '业务失败', 'error': '执行错误',
                'missing': '未观测', 'unsupported': '未支持'}
    rows = []
    for row in result['rows']:
        cells = []
        for profile in result['profiles']:
            status = row['statuses'][profile]
            check = row['observations'][profile]
            detail = ''
            if check:
                detail = '<details><summary>预期／实际／证据</summary><pre>' + encoded(check) + '</pre></details>'
            cells.append('<td class="' + status + '">' + statuses[status] + detail + '</td>')
        rows.append('<tr><th>' + escape(row['id']) + '<small>' + escape(row['classification'])
                    + '</small></th>' + ''.join(cells) + '</tr>')
    runs_html = []
    for run in result['runs']:
        links = local_link(run.get('trace'), '逐步回放 trace.zip')
        images = []
        for screenshot in run.get('screenshots', []):
            link = local_link(screenshot, '实际截图')
            if link:
                images.append(link)
        runs_html.append('<section><h2>' + escape(labels.get(run['profile'], run['profile']))
                         + '</h2><p>' + links + ' '.join(images) + '</p><details><summary>环境与原始记录</summary><pre>'
                         + encoded(run) + '</pre></details></section>')
    columns = ''.join('<th>' + escape(labels.get(name, name)) + '</th>' for name in result['profiles'])
    html = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>真实应用一致性测试报告</title>
<style>body{font:16px/1.7 "Microsoft YaHei",sans-serif;max-width:1400px;margin:auto;padding:24px;background:#f5f7fa;color:#183145}h1{margin-bottom:8px}table{width:100%;border-collapse:collapse;background:white}td,th{border:1px solid #d6e0e8;padding:14px;text-align:left;vertical-align:top}small{display:block;font-weight:normal;font-size:12px}.passed{color:#176445}.failed{color:#a32034}.missing,.unsupported,.error{color:#805100}section{padding:18px;margin-top:18px;background:white;border-radius:8px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.6 Consolas,monospace;color:#183145}a{color:#1758a4}.notice{border-left:5px solid #c58c2b;padding:14px;background:#fff4db}details{margin-top:8px}@media(max-width:700px){body{padding:10px}td,th{padding:7px;font-size:12px}}</style>
<h1>真实开源应用 · 一致性测试</h1>'''
    html += '<p>本次结论：<strong>' + escape(result['verdict']) + '</strong> · ' + encoded(result['counts']) + '</p>'
    html += '<p class="notice">' + escape(result['scope']) + ' 三端同错仍为失败；布局允许适配。'
    html += '表格中的数量是测试位置，不是独立缺陷数。未支持、未观测和执行错误不算通过。</p>'
    html += '<table><thead><tr><th>业务要求</th>' + columns + '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table>'
    html += ''.join(runs_html) + '<section><h2>运行元数据</h2><pre>'
    html += encoded({key: value for key, value in result.items() if key not in ('rows', 'runs')}) + '</pre></section></html>'
    destination = output / 'report.html'
    destination.write_text(html, encoding='utf-8')
    return destination
