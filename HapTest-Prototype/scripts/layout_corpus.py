"""Run the layout comparator over every aligned native capture of one recorded three-device build."""
import argparse
from collections import Counter
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haprepair.layout_consistency import ROLES, compare_layout, inspect_layout

CORPORA = {
    # name: (bundle, phone, tablet, 2in1). Each row is one HAP exercised by the same scripted tasks on all three devices.
    'dual-repair': ('cn.lancenas.joplinhap.haptest20261207dualmodel', 'deepseek-dual-native-20261207/native-phone',
                    'deepseek-dual-native-20261207/native-tablet', 'deepseek-dual-native-20261207-pc-desktop-ready/native-2in1'),
    'manual-reference': ('cn.lancenas.joplinhap.haptest20261124func', 'mate70-native-20261202/native-candidate-ready',
                         'candidate-tablet-verified-20261202/native-tablet', 'candidate-device-regression-20261202-retry/native-2in1'),
    'literal-baseline': ('cn.lancenas.joplinhap.haptest20261208literalbase', 'project-proposal-20261208-phone/native-baseline',
                         'project-proposal-20261208/native-baseline', 'project-proposal-20261208-2in1/native-baseline'),
    'literal-reference': ('cn.lancenas.joplinhap.haptest20261208literalref', 'project-proposal-20261208-phone/native-reference',
                          'project-proposal-20261208/native-reference', 'project-proposal-20261208-2in1/native-reference'),
    'fixed': ('cn.lancenas.joplinhap.haptest20261217fixed', 'layout-native-20261217/native-fixed-phone',
              'layout-native-20261217/native-fixed-tablet', 'layout-native-20261217/native-fixed-2in1'),
}

def aligned(folders):
    """Align captures by the whole step-label sequence, so one extra launch does not shift every later page."""
    files = {r: sorted((ROOT / 'out' / f / 'observations').iterdir()) for r, f in folders.items()}
    labels = {r: [p.name[5:] for p in rows] for r, rows in files.items()}
    position = {}
    for role in ROLES[1:]:
        blocks = SequenceMatcher(None, labels['phone'], labels[role], autojunk=False).get_matching_blocks()
        position[role] = {m.a+i: m.b+i for m in blocks for i in range(m.size)}
    return [(f'{labels["phone"][i]}@{i+1:04}', dict(phone=files['phone'][i] / 'native.json',
             **{r: files[r][position[r][i]] / 'native.json' for r in ROLES[1:]}))
            for i in range(len(files['phone'])) if all(i in position[r] for r in ROLES[1:])]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('corpus', choices=CORPORA)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    bundle, *folders = CORPORA[args.corpus]
    haps = {json.loads((ROOT / 'out' / f / 'report.json').read_text(encoding='utf-8'))['hap_sha256'] for f in folders}
    if len(haps) != 1:
        raise SystemExit('三端不是同一个安装包，不能对比')
    pages, skipped, totals, distinct = [], [], Counter(), {}
    for label, files in aligned(dict(zip(ROLES, folders))):
        try:
            screens = {r: inspect_layout(json.loads(p.read_text(encoding='utf-8')), bundle) for r, p in files.items()}
        except ValueError as error:
            skipped.append(dict(label=label, reason=str(error), files={r: p.relative_to(ROOT).as_posix() for r, p in files.items()}))
            continue
        checks = compare_layout(label, screens)
        totals.update((c['kind'], c['status'], c['classification']) for c in checks)
        for c in checks:
            if c['status'] != 'passed':
                key = json.dumps([c['kind'], c['classification'], c['label'],
                                  {r: v['state'] for r, v in c['actual'].items()} if c['kind'] == 'layout' else c['actual']], ensure_ascii=False)
                distinct.setdefault(key, []).append(label)
        pages.append(dict(label=label, keyboard={r: bool(screens[r]['keyboard']) for r in ROLES},
                          files={r: dict(path=p.relative_to(ROOT).as_posix(), sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for r, p in files.items()},
                          checks=checks))
    result = dict(corpus=args.corpus, bundle=bundle, hap_sha256=haps.pop(), analyzer_sha256=hashlib.sha256((ROOT / 'haprepair/layout_consistency.py').read_bytes()).hexdigest(),
                  captured={r: len(list((ROOT / 'out' / f / 'observations').iterdir())) for r, f in zip(ROLES, folders)}, not_comparable=skipped, pages=len(pages), captures=3*len(pages),
                  totals=[dict(kind=k, status=s, classification=c, rows=n) for (k, s, c), n in sorted(totals.items())],
                  distinct_findings=[dict(zip(('kind', 'classification', 'label', 'states'), json.loads(k)), pages=len(v), first=v[0])
                                     for k, v in sorted(distinct.items(), key=lambda row: -len(row[1]))], details=pages)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print(json.dumps({k: result[k] for k in ('pages', 'captures', 'totals')}, ensure_ascii=False, indent=1))
    for row in result['distinct_findings']:
        print(row['pages'], row['classification'], row['kind'], row['label'][:40], json.dumps(row['states'], ensure_ascii=False)[:260], row['first'])


if __name__ == '__main__':
    main()
