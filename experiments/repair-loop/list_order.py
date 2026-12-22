"""After a note is opened and left, its card should be first in the main list (the app sorts by update time, and leaving saves).

Counts, in every recorded native run, how often the list still showed the old order. Read-only; no device, no model."""
import json
from pathlib import Path
import re
import sys

OUT = Path(__file__).resolve().parents[1]


def walk(node):
    yield node.get('attributes', {})
    for child in node.get('children', []):
        yield from walk(child)


def titles(path):
    """Note titles of the main list from top to bottom, or nothing on other pages."""
    found, editor = [], False
    for a in walk(json.loads(path.read_text(encoding='utf-8'))):
        text = a.get('text') or ''
        editor |= a.get('type') == 'Button' and text == '📎 附件'
        if a.get('type') == 'Text' and re.fullmatch(r'HapTest[A-Za-z]+', text):
            found.append((int(re.findall(r'-?\d+', a['bounds'])[1]), text))
    return [] if editor else [t for _, t in sorted(found)]


rows = []
for folder in sorted(p for p in OUT.glob('**/observations') if p.is_dir() and 'before-match-fix' not in p.parts):
    steps = sorted(folder.glob('[0-9]*-*'))
    for index, step in enumerate(steps):
        match = re.match(r'\d+-editor-loaded-(HapTest\w+)-controls$', step.name)
        if not match or not (step/'native.json').is_file():
            continue
        note, before = match[1], []
        for earlier in reversed(steps[:index]):
            before = titles(earlier/'native.json') if (earlier/'native.json').is_file() else []
            if before:
                break
        later = []
        for after in steps[index+1:]:
            if re.match(r'\d+-(open|main-after-start)', after.name) or not (after/'native.json').is_file():
                break
            seen = titles(after/'native.json')
            if seen:
                later.append((after.name, seen, (after/'native.json').stat().st_mtime))
        if len(before) < 2 or before[0] == note or note not in before or not later or note not in later[0][1]:
            continue                                  # nothing to reorder, or the note was deleted or another page came next
        stale = [name for name, seen, _ in later if seen[0] != note]
        rows.append(dict(run=folder.parent.relative_to(OUT).as_posix(), note=note, observations=len(later), stale=len(stale), first=stale[0] if stale else None, lastStillStale=later[-1][1][0] != note,
                         seconds=round(later[-1][2]-later[0][2], 1)))
if __name__ == '__main__':
    Path(sys.argv[1]).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    runs = {}
    for r in rows:
        runs.setdefault(r['run'], []).append(r)
    print('returns', len(rows), 'stale', sum(r['stale'] > 0 for r in rows), 'runs', len(runs))
    for run, group in runs.items():
        bad = [r for r in group if r['stale']]
        print(len(group), len(bad), run, [(r['note'], r['first'], f"{r['stale']}/{r['observations']}", r['seconds']) for r in bad])
