"""Exhaustive controlled geometry faults on recorded native trees. No device or model access.

Faults are applied to the raw dump of one device at a time, for every eligible control (none hand-picked), then
travel through the same import, scoping and comparison code as live evidence. They were written by the same author
as the rules, so the rates measure the implementation and its thresholds, not recall on faults found in the wild.
"""
import argparse
from collections import defaultdict
import copy
import hashlib
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from haprepair.consistency_discovery import compare_checkpoint
from haprepair.evidence import import_haptest
from haprepair.layout_consistency import ROLES, _box, compare_layout, inspect_layout
from haprepair.native_scope import scope_application
from layout_corpus import CORPORA, aligned

FORMAL = ROOT / 'out/portal-runs/rd5f54fa01a964dde/consistency'
STEPS = ('main-after-reopen', 'real-tag-visible', 'explicit-query-HapTestBravo-semantic-page', 'actual-empty-trash', 'dialog----before')


def base_pages():
    report = json.loads((FORMAL / 'report.json').read_text(encoding='utf-8'))
    for point in report['checkpoints'][:3]:           # the fourth page repeats the second
        files = {r: (FORMAL / point['observations'][r]['evidence']).with_name('native.json') for r in ROLES}
        yield point['label'], report['application']['bundle'], files
    bundle, *folders = CORPORA['dual-repair']
    pages = aligned(dict(zip(ROLES, folders)))
    for step in STEPS:
        yield next((label, bundle, files) for label, files in pages if label.startswith(step + '@'))


def text_box(box):
    return '[{},{}][{},{}]'.format(*(round(v) for v in box))


def at(raw, path):
    for index in path.split('/')[1:]:
        raw = raw['children'][int(index)]
    return raw


def walk(node):
    yield node
    for child in node['children']:
        yield from walk(child)


def rewrite(node, laid=lambda b: b, seen=lambda b: b):
    """Transform laid-out boxes and derive what stays on screen."""
    for item in walk(node):
        a = item['attributes']
        orig, shown = _box(a, 'origBounds'), _box(a, 'bounds')
        if orig:
            a['origBounds'] = text_box(laid(orig))
        if shown:
            a['bounds'] = text_box(seen(laid(shown)))


def move(dx, dy):
    return lambda b: (b[0]+dx, b[1]+dy, b[2]+dx, b[3]+dy)


def clip(area):
    return lambda b: (min(max(b[0], area[0]), area[2]), min(max(b[1], area[1]), area[3]),
                      max(min(b[2], area[2]), area[0]), max(min(b[3], area[3]), area[1]))


def faults(raw, target, others, window):
    """Yield (operator, magnitude, mutated tree). Percentages describe the control itself."""
    path, box = target['path'], target['box']
    width, height = box[2]-box[0], box[3]-box[1]

    def edit():
        tree = copy.deepcopy(raw)
        return tree, at(tree, path)
    for share in (5, 10, 25, 50, 75):
        tree, node = edit()
        rewrite(node, move(window[2]-box[2]+width*share/100, 0), clip(window))
        yield 'shift-out', share, tree
        tree, node = edit()
        rewrite(node, seen=clip((box[0], box[1], box[2], box[3]-height*share/100)))
        yield 'clip', share, tree
    tree, node = edit()
    rewrite(node, lambda b: (b[0], box[1], b[2], box[1]+1))
    yield 'collapse', 100, tree
    for share in (10, 20, 30, 50, 70):
        tree, node = edit()
        rewrite(node, lambda b: (b[0], box[1]+(b[1]-box[1])*(1-share/100), b[2], box[1]+(b[3]-box[1])*(1-share/100)))
        yield 'shrink-height', share, tree
        tree, node = edit()
        rewrite(node, lambda b: (box[0]+(b[0]-box[0])*(1-share/100), b[1], box[0]+(b[2]-box[0])*(1-share/100), b[3]))
        yield 'shrink-width', share, tree
    peers = sorted((o for o in others if not (o['path']+'/').startswith(path+'/') and not (path+'/').startswith(o['path']+'/')),
                   key=lambda o: (abs(o['box'][1]-box[1])+abs(o['box'][0]-box[0]), o['path']))
    for share in (5, 10, 25, 50, 75, 100):
        for peer in peers:
            goal = peer['box']
            shared = min(width, goal[2]-goal[0])*share/100
            x = next((x for x in (goal[2]-shared, goal[0]-width+shared) if x >= window[0] and x+width <= window[2]), None)
            if x is not None and goal[1]+height <= window[3]:
                tree, node = edit()
                rewrite(node, move(x-box[0], goal[1]-box[1]))
                yield 'overlap', share, tree
                break
        tree, node = edit()
        area = text_box((box[0], box[1], box[0]+width*share/100, box[3]))
        at(tree, path.rsplit('/', 1)[0])['children'].append({'attributes': dict(type='Column', id='', key='', text='', description='',
            enabled='true', visible='true', clickable='false', scrollable='false', clip='false', zIndex='0',
            backgroundColor='#FFFFFFFF', bounds=area, origBounds=area), 'children': []})
        yield 'cover', share, tree
    parent = path.rsplit('/', 1)[0]
    below = [o for o in others if o['path'].rsplit('/', 1)[0] == parent and o['box'][1] >= box[3]-2]
    if below:
        peer = min(below, key=lambda o: o['box'][1])
        tree, node = edit()
        rewrite(at(tree, peer['path']), move(0, box[1]-peer['box'][1]))
        rewrite(node, move(0, peer['box'][3]-box[3]))
        yield 'swap-order', 100, tree
    tree, node = edit()
    at(tree, parent)['children'].remove(node)
    yield 'remove', 100, tree
    tree, node = edit()
    node['attributes']['backgroundColor'] = '#FFFFFFFF' if target['type'] != 'Text' else '#FF000000'
    yield 'recolour', 100, tree


def harmless(raw, window, role):
    """Changes a responsive layout or a capture may legitimately contain."""
    for factor in (.5, .8, 1.25, 2):
        tree = copy.deepcopy(raw)
        rewrite(tree, lambda b: tuple(v*factor for v in b))
        yield 'rescale', factor, tree
    tree = copy.deepcopy(raw)
    for index, item in enumerate(walk(tree)):
        if index:
            orig = _box(item['attributes'], 'origBounds')
            if orig:
                item['attributes']['origBounds'] = text_box(tuple(v + (-1, 0, 1)[(index+i) % 3] for i, v in enumerate(orig)))
    yield 'one-pixel-rounding', 1, tree
    if role == '2in1':
        for dx, dy in ((-200, -100), (150, 80)):
            tree = copy.deepcopy(raw)
            for child in tree['children']:
                rewrite(child, move(dx, dy))
            yield 'window-moved', dx, tree


def evaluate(output):
    rows, pages = [], []
    for label, bundle, files in base_pages():
        raws = {r: json.loads(p.read_text(encoding='utf-8')) for r, p in files.items()}

        def observed(raw):
            scoped = scope_application(raw, import_haptest(raw, 'mutation'), bundle)
            return dict(scoped, foreground_verified=True, evidence='evidence.json', screenshot='native.png')
        screens, contents = {r: inspect_layout(raws[r], bundle) for r in ROLES}, {r: observed(raws[r]) for r in ROLES}

        def flagged(checks):
            return {(c['kind'], c['label']) for c in checks if c['status'] in ('failed', 'error')}
        clean = compare_layout(label, screens)
        base_layout, base_content = flagged(clean), {c['name'] for c in compare_checkpoint(label, contents) if c['status'] != 'passed'}
        base_review = {c['label'] for c in clean if c['status'] == 'review'}
        good = {c['label'] for c in clean if c['kind'] == 'layout' and c['status'] == 'passed' and 'count' not in c['actual']['phone']}
        pages.append(dict(label=label, controls=len([c for c in clean if c['kind'] == 'layout']), eligible=len(good),
                          files={r: dict(path=p.relative_to(ROOT).as_posix(), sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for r, p in files.items()}))

        def judge(role, raw, name):
            layout = compare_layout(label, dict(screens, **{role: inspect_layout(raw, bundle)}))
            content = {c['name'] for c in compare_checkpoint(label, dict(contents, **{role: observed(raw)})) if c['status'] != 'passed'}
            new = flagged(layout) - base_layout
            named = ('layout', name) in new or any(name in json.dumps(c['actual'], ensure_ascii=False)
                                                  for c in layout if c['kind'] != 'layout' and c['status'] == 'failed')
            review = {c['label'] for c in layout if c['status'] == 'review'} - base_review
            return dict(content=len(content-base_content), layout=len(new), names_target=bool(name) and named, review=len(review))
        for role in ROLES:
            targets = [s for s in screens[role]['subjects'] if s['label'] in good]
            for target in targets:
                for operator, size, raw in faults(raws[role], target, targets, screens[role]['window']):
                    rows.append(dict(page=label, role=role, control=target['label'], type=target['type'], operator=operator,
                                     magnitude=size, **judge(role, raw, target['label'])))
            for operator, size, raw in harmless(raws[role], screens[role]['window'], role):
                rows.append(dict(page=label, role=role, control=None, type=None, operator=operator, magnitude=size, **judge(role, raw, '')))
        print(label, len(rows), flush=True)
    groups = defaultdict(list)
    for row in rows:
        groups[row['operator'], row['magnitude']].append(row)
    table = [dict(operator=o, magnitude=m, cases=len(g), content_detected=sum(r['content'] > 0 for r in g),
                  layout_detected=sum(r['layout'] > 0 for r in g), target_named=sum(r['names_target'] for r in g),
                  only_for_review=sum(r['layout'] == 0 and r['review'] > 0 for r in g),
                  layout_rows_when_detected=statistics.median([r['layout'] for r in g if r['layout']] or [0]))
             for (o, m), g in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1]))]
    sha = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in
           ('haprepair/layout_consistency.py', 'haprepair/consistency_discovery.py', 'scripts/layout_mutation.py')}
    output.write_text(json.dumps(dict(code=sha, pages=pages, cases=len(rows), table=table, rows=rows), ensure_ascii=False, indent=1)+'\n', encoding='utf-8')
    for row in table:
        print('{operator:20}{magnitude:>7} n={cases:<5} 内容 {content_detected:<5} 布局 {layout_detected:<5} 点名 {target_named:<5} 仅提示 {only_for_review:<4} 行 {layout_rows_when_detected}'.format(**row))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    evaluate(parser.parse_args().output)
