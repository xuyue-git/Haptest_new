"""A reproducible browser experiment with explicitly injected, known CSS defects."""
from __future__ import annotations

from pathlib import Path
import shutil
import time

from .analysis import analyze, compare
from .browser import capture_web
from .evidence import write_json
from .repair import apply_patchset, build_prompt, make_patch
from .report import write_report


def demo(output: Path) -> Path:
    if output.exists() and any(output.iterdir()):
        raise ValueError('Demo output must be empty; choose a new directory to preserve previous evidence')
    started = time.monotonic()
    output.mkdir(parents=True, exist_ok=True)
    fixture = Path(__file__).resolve().parents[1] / 'examples/meal-demo'
    source = output / 'source'
    shutil.copytree(fixture, source)
    runs, before_by_width = [], {}
    viewports = [(390, 844), (820, 900)]
    for width, height in viewports:
        folder = output / f'before-{width}'
        evidence = capture_web((source / 'index.html').resolve().as_uri(), folder, 'meal-save', width, height)
        analysis = analyze(evidence, source)
        write_json(folder / 'analysis.json', analysis)
        before_by_width[width] = evidence
        runs.append(dict(label=f'修复前 · {width}px', evidence=evidence, analysis=analysis, screenshot=folder/'screenshot.png'))
    narrow = runs[0]['analysis']
    kinds = {issue['kind'] for issue in narrow['issues']}
    if kinds != {'horizontal-overflow', 'text-clipping', 'occlusion'}:
        raise AssertionError(f'Fixture did not exhibit all intended fault types: {kinds}')
    if runs[1]['analysis']['issues']:
        raise AssertionError('Wide viewport control unexpectedly has defects')
    # This is a fixture-specific deterministic baseline, never labeled as a model repair.
    edits = [
        {'path': 'style.css', 'old': '.dashboard { width: 600px; }', 'new': '.dashboard { width: 100%; }'},
        {'path': 'style.css', 'old': '.meal-name { width: 150px; white-space: nowrap; overflow: hidden; }',
         'new': '.meal-name { width: auto; white-space: normal; overflow: visible; overflow-wrap: anywhere; }'},
        {'path': 'style.css', 'old': '.promo { bottom: 70px; height: 56px; z-index: 10; }',
         'new': '.promo { bottom: 140px; height: 56px; z-index: 10; }'},
    ]
    patch = make_patch(source, edits, 'fixture-specific-rule-baseline; NOT an LLM result')
    write_json(output / 'candidate.patch.json', patch)
    (output / 'candidate.diff').write_text(patch['diff'], encoding='utf-8')
    for mode in ('source-only', 'source-and-evidence'):
        write_json(output / f'prompt-{mode}.json', build_prompt(source, ['style.css', 'index.html'], narrow, mode))
    apply_patchset(source, patch)
    comparisons = []
    for width, height in viewports:
        folder = output / f'after-{width}'
        evidence = capture_web((source / 'index.html').resolve().as_uri(), folder, 'meal-save', width, height,
                               checks=[{'action': 'assert_visible', 'selector': '#save'},
                                       {'action': 'click', 'selector': '#save'},
                                       {'action': 'assert_text', 'selector': '#status', 'value': '已保存 1 条饮食记录'}])
        analysis = analyze(evidence, source)
        write_json(folder / 'analysis.json', analysis)
        comparison = compare(before_by_width[width], evidence)
        comparison['label'] = f'{width}px 修复回归'
        comparisons.append(comparison)
        runs.append(dict(label=f'修复后 · {width}px', evidence=evidence, analysis=analysis, screenshot=folder/'screenshot.png'))
        if analysis['issues'] or evidence['page_errors'] or not all(c['passed'] for c in evidence['checks']):
            raise AssertionError(f'Regression failed at {width}px; inspect saved evidence')
        if comparison['unverifiable'] or comparison['text_changes'] or comparison['removed_id_nodes']:
            raise AssertionError('Repair removed or altered required elements; inspect evidence')
    write_json(output / 'experiment.json', {'kind': 'injected-browser-fixture', 'not_device_test': True, 'llm_called': False,
               'viewports': viewports, 'before': [r['analysis']['issues'] for r in runs[:2]],
               'after': [r['analysis']['issues'] for r in runs[2:]], 'comparisons': comparisons,
               'elapsed_seconds': round(time.monotonic()-started, 3), 'result': 'PASS',
               'limits': 'One injected page, two viewports. No statistical repair-rate or research novelty claim.'})
    return write_report(output, runs, comparisons, patch, '从运行差异到补丁回归')
