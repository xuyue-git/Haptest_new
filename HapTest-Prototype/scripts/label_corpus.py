"""Run the painted-label check over every aligned page of the recorded corpora. No device or model access."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from PIL import Image
from haprepair.layout_consistency import ROLES, inspect_layout
from haprepair.layout_report import compare_labels, inspect_labels
from layout_corpus import CORPORA, aligned


def main(output):
    corpora = {}
    for name, (bundle, *folders) in CORPORA.items():
        states, findings, closest, pages = Counter(), {}, {}, 0
        for label, files in aligned(dict(zip(ROLES, folders))):
            screens = {}
            for role, path in files.items():
                raw = json.loads(path.read_text(encoding='utf-8'))
                with Image.open(path.with_name('native.png')) as opened:
                    upright = opened.convert('RGB').transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                screens[role] = inspect_labels(upright, raw, inspect_layout(raw, bundle))
                for row in screens[role]:
                    states[role, row['state']] += 1
                    if row['state'] == 'painted':
                        key = row['label']
                        closest[key] = min(closest.get(key, 9), row['ink_width'])
            pages += 1
            for check in compare_labels(label, screens):
                if check['status'] != 'passed':
                    key = json.dumps([check['label'], check['classification'], {r: v['state'] for r, v in check['actual'].items()}], ensure_ascii=False)
                    findings.setdefault(key, []).append(label)
        corpora[name] = dict(pages=pages, buttons={r: {s: n for (q, s), n in states.items() if q == r} for r in ROLES},
                             findings=[dict(zip(('label', 'classification', 'states'), json.loads(k)), pages=len(v), first=v[0])
                                       for k, v in sorted(findings.items(), key=lambda row: -len(row[1]))],
                             smallest_painted=dict(sorted(closest.items(), key=lambda row: row[1])[:12]))
        print(name, json.dumps(corpora[name], ensure_ascii=False), flush=True)
    sha = {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in ('haprepair/layout_report.py', 'haprepair/layout_consistency.py', 'scripts/label_corpus.py')}
    Path(output).write_text(json.dumps(dict(code=sha, corpora=corpora), ensure_ascii=False, indent=1) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main(sys.argv[1])
