"""Run the touching-button check over the recorded captures. No device or model access.

The rule was written after seeing the generated toolbar patch, so that build shows what prompted it and is no independent
detection test. The other builds and the second application only show how often the rule speaks up without a reason.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from haprepair.layout_consistency import ROLES, inspect_layout
from haprepair.layout_spacing import compare_spacing, inspect_spacing
from layout_corpus import CORPORA, aligned

PATCHED = ('cn.lancenas.joplinhap.haptest20261217model', *[f'layout-native-20261217/native-model-{r}' for r in ROLES])
SECOND_APP = 'com.caloriebuddies.harmony'


def builds():
    results = {}
    for name, (bundle, *folders) in dict(CORPORA, **{'model-toolbar': PATCHED}).items():
        pages, judged, reported, rows = 0, 0, 0, {}
        for label, files in aligned(dict(zip(ROLES, folders))):
            screens = {}
            for role, path in files.items():
                raw = json.loads(path.read_text(encoding='utf-8'))
                screens[role] = inspect_spacing(raw, inspect_layout(raw, bundle))
            checks = compare_spacing(label, screens)
            pages, judged = pages+1, judged+bool(checks)
            found = [c for c in checks if c['status'] != 'passed']
            reported += bool(found)
            for c in found:
                key = json.dumps([c['label'], c['classification'], {r: v['state'] for r, v in c['actual'].items()}], ensure_ascii=False)
                rows.setdefault(key, []).append(label)
        results[name] = dict(pages=pages, judged=judged, reported=reported,
                             findings=[dict(zip(('label', 'classification', 'states'), json.loads(k)), pages=len(v), first=v[0]) for k, v in rows.items()])
        print(name, json.dumps(results[name], ensure_ascii=False), flush=True)
    return results


def second_app():
    """Single screens of another application; only the per-screen measurement applies."""
    count, unique, hits = Counter(), set(), []
    for path in sorted((ROOT / 'out').rglob('native.json')):
        text = path.read_bytes()
        if SECOND_APP.encode() not in text:
            continue
        raw = json.loads(text)
        try:
            found = inspect_spacing(raw, inspect_layout(raw, SECOND_APP))
        except ValueError as error:
            count['not inspectable: ' + str(error)] += 1
            continue
        count['screens'] += 1
        unique.add(hashlib.sha256(text).hexdigest())
        count['filled_buttons'] += len(found['buttons'])
        count['screens_with_two_or_more'] += len(found['buttons']) > 1
        if found['pairs']:
            names = {b['identity']: b['label'] for b in found['buttons']}
            hits.append(dict(file=path.relative_to(ROOT).as_posix(), pairs=[[names[p['first']], names[p['second']], p['gap_px'], p['direction']] for p in found['pairs']]))
    result = dict(count, distinct_dumps=len(unique), touching=hits)
    print(SECOND_APP, json.dumps(dict(result, touching=len(hits)), ensure_ascii=False), hits[:5], flush=True)
    return result


if __name__ == '__main__':
    code = {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in ('haprepair/layout_spacing.py', 'haprepair/layout_consistency.py', 'scripts/spacing_corpus.py')}
    Path(sys.argv[1]).write_text(json.dumps(dict(code=code, builds=builds(), secondApplication=second_app()), ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
