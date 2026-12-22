"""Portable, escaped HTML report with original captured screenshots."""
from __future__ import annotations

import base64
from html import escape
import json
from pathlib import Path

from . import __version__
from .evidence import write_json


def write_report(output: Path, runs: list[dict], comparisons: list[dict] | None = None,
                 patch: dict | None = None, title: str = 'HapTest · Evidence & Repair') -> Path:
    output.mkdir(parents=True, exist_ok=True)
    comparisons = comparisons or []
    cards = []
    for run in runs:
        evidence, analysis = run['evidence'], run['analysis']
        screenshot = run.get('screenshot')
        figure = '<div class="no-image">未提供截图</div>'
        if screenshot and Path(screenshot).is_file():
            image = base64.b64encode(Path(screenshot).read_bytes()).decode('ascii')
            figure = f'<img alt="原始运行截图" src="data:image/png;base64,{image}">'
        rows = []
        for issue in analysis['issues']:
            sources = '<br>'.join(escape(f"{s['path']}:{s['line']} [{s['basis']}]") for s in issue['source_candidates'][:4]) or '尚未定位'
            rows.append(f'<tr><td><b>{escape(issue["kind"])}</b><br><code>{escape(issue["node"])}</code></td>'
                        f'<td>{escape(issue["observation"])}</td><td>{sources}</td></tr>')
        table = ('<table><thead><tr><th>候选问题</th><th>观测依据</th><th>源码候选</th></tr></thead><tbody>'
                 + ''.join(rows) + '</tbody></table>') if rows else '<p class="good">当前规则未观察到缺陷。</p>'
        checks = evidence.get('checks', [])
        checks_text = ', '.join(f"{c['action']} {c.get('selector')}: {'PASS' if c['passed'] else 'FAIL'}" for c in checks) or '未执行功能检查'
        warnings = analysis['warnings'] + (["未支持的检查：" + ', '.join(analysis['unsupported'])] if analysis['unsupported'] else [])
        cards.append(f'<section class="run"><div class="capture">{figure}</div><div class="details">'
                     f'<div class="eyebrow">{escape(evidence["producer"])}</div><h2>{escape(run["label"])}</h2>'
                     f'<p>{evidence["viewport"]["width"]} × {evidence["viewport"]["height"]} · {len(analysis["issues"])} 个候选问题</p>'
                     f'{table}<p class="checks">{escape(checks_text)}</p>'
                     f'<details><summary>证据与能力边界</summary><ul>{"".join("<li>"+escape(w)+"</li>" for w in warnings)}</ul>'
                     f'<pre>{escape(json.dumps(analysis, ensure_ascii=False, indent=2))}</pre></details></div></section>')
    diffs = ''.join('<article><h3>' + escape(c.get('label', c['scenario'])) + '</h3><p>'
                    + escape(f"消失 {len(c['resolved'])} · 新增 {len(c['new'])} · 持续 {len(c['persistent'])} · 无法复核 {len(c['unverifiable'])}")
                    + '</p><details><summary>对照数据</summary><pre>' + escape(json.dumps(c, ensure_ascii=False, indent=2))
                    + '</pre></details></article>' for c in comparisons)
    patch_html = ''
    if patch:
        patch_html = '<section class="patch"><h2>候选补丁</h2><p>' + escape(patch['origin']) + '</p><pre>' + escape(patch['diff']) + '</pre></section>'
    summary = {'runs': [{'label': r['label'], 'analysis': r['analysis'], 'checks': r['evidence'].get('checks', [])} for r in runs],
               'comparisons': comparisons, 'patch_origin': patch.get('origin') if patch else None}
    write_json(output / 'report.json', summary)
    page = '''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HapTest Research Report</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f7;color:#192c35;font:15px/1.65 "Microsoft YaHei",Arial,sans-serif}
header{background:#122d37;color:white;padding:42px max(24px,calc((100% - 1180px)/2)) 34px}header p{max-width:900px;color:#b8cdd5}
h1{font-size:34px;letter-spacing:-1px;margin:8px 0}.eyebrow{font-size:11px;letter-spacing:2px;color:#63969b;text-transform:uppercase}
main{max-width:1228px;margin:auto;padding:24px}.notice{padding:18px 22px;border-left:4px solid #c69e53;background:#fff6e4;margin-bottom:24px}
.comparisons{display:flex;gap:16px;flex-wrap:wrap}.comparisons article{flex:1;background:white;padding:18px 24px;border-radius:12px;min-width:240px}
.run{display:grid;grid-template-columns:240px 1fr;gap:28px;background:white;border-radius:16px;padding:24px;margin-top:24px;align-items:start}
.capture{background:#eef2f3;border:1px solid #dce4e7;border-radius:12px;overflow:hidden}.capture img{display:block;width:100%;height:auto}
h2{margin:6px 0 10px;font-size:23px}.details{min-width:0}table{width:100%;border-collapse:collapse;font-size:12px}th,td{text-align:left;padding:12px 8px;border-bottom:1px solid #e6edef;vertical-align:top;overflow-wrap:anywhere}
th{color:#667b86;font-size:11px}code{font-size:11px;color:#596f79}details{margin-top:14px}summary{cursor:pointer;color:#52707c}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef3f5;padding:16px;border-radius:8px;font:12px/1.7 Consolas,monospace;max-height:450px;overflow:auto}
.good{color:#23705c}.checks{font-size:12px;background:#f0f6f2;padding:12px;border-radius:8px}.patch{background:white;padding:24px;border-radius:16px;margin-top:24px}
footer{padding:28px;color:#6d7f86;font-size:12px;text-align:center}@media(max-width:760px){.run{grid-template-columns:1fr}.capture{max-width:300px;margin:auto}h1{font-size:27px}main{padding:12px}table{font-size:11px}}
</style></head><body>'''
    page += f'<header><div class="eyebrow">HapTest Research Prototype / v{__version__}</div><h1>{escape(title)}</h1><p>运行证据 · 缺陷候选 · 源码关联 · 补丁 · 回归。截图来自真实运行；结论受采集能力与检查范围约束。</p></header>'
    provenance = '补丁来自真实模型，自动应用仅限隔离工作副本；请检查回归是否通过。' if patch and patch['origin'].startswith('real-model:') else '规则演示不等于大模型修复效果。'
    page += '<main><div class="notice">本报告不代表鸿蒙设备验收。' + provenance + ' 无已知故障不等于全功能通过。请同时检查功能断言、未支持项与数据来源。</div>'
    page += '<div class="comparisons">' + diffs + '</div>' + ''.join(cards) + patch_html
    page += '</main><footer>独立研究原型 · HapTest 上游 Apache-2.0 · 证据与推断分开记录</footer></body></html>'
    destination = output / 'report.html'
    destination.write_text(page, encoding='utf-8')
    return destination
