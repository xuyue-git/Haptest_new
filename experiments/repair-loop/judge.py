"""Second look at a finished repair loop, straight from the recorded control trees, reports and sources.

The loop's own verdict functions are not used here. python judge.py <run>; writes <run>-judgement.json beside the run."""
from collections import Counter
import difflib
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
read = lambda p: json.loads(Path(p).read_text(encoding='utf-8'))
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
LABELS = ['B', 'I', 'S', 'H', '• 列表', '☑ 待办', '<>', '{ }', '🔗', '🖼 图片', '📎 附件']
ROLES = ('phone', 'tablet', '2in1')
IGNORED = {'.hvigor', 'build', 'oh_modules', 'node_modules', '.idea', '.git', '.haprepair-backups', 'local.properties'}


def walk(node):
    yield node.get('attributes', {})
    for child in node.get('children', []):
        yield from walk(child)


def box(text):
    return [int(v) for v in re.findall(r'-?\d+', text)]


def toolbar(path):
    """Visible and laid-out box of each toolbar button, read from the raw tree."""
    found = {}
    for a in walk(read(path)):
        if a.get('type') == 'Button' and a.get('text') in LABELS:
            found.setdefault(a['text'], (box(a['bounds']), box(a.get('origBounds') or a['bounds'])))
    return found


def files(root):
    return {p.relative_to(root).as_posix(): sha(p) for p in Path(root).rglob('*') if p.is_file() and not IGNORED & set(p.relative_to(root).parts)}


def main(run):
    folder = HERE/run
    outcome, plan = read(folder/'outcome.json'), read(folder/'plan.json')
    last = max(int(p.stem.rsplit('-', 1)[1]) for p in folder.glob('pages-tasks-*.json'))      # the last version that was tested in full
    package = read(folder/f'package-{last}.json')
    base = Path(read(ROOT/'out/deepseek-dual-native-20261207/build.json')['source'])
    problems, devices = [], {}
    for role in ROLES:
        done = [p for p in sorted(folder.glob(f'native-tasks-{last}-{role}-*')) if read(p/'report.json')['verdict'] in ('passed', 'failed')]
        stopped = len(list(folder.glob(f'native-tasks-{last}-{role}-*')))-len(done)
        report = read(done[-1]/'report.json')
        rows = dict(tasks={c['id']: c['status'] for c in report['checks']}, interruptedRuns=stopped, editorPages=0, withKeyboard=0, smallestGap=None, rowCounts=Counter(), notFullyVisible=Counter())
        for tree in sorted((done[-1]/'observations').glob('*/native.json')):
            found = toolbar(tree)
            if len(found) < 3:
                continue
            if any('inputmethod' in (a.get('bundleName') or '').lower() or (a.get('type') or '') == 'Keyboard' for a in walk(read(tree))):
                rows['withKeyboard'] += 1
                continue
            rows['editorPages'] += 1
            for label in LABELS:
                if label not in found or any(abs(x-y) > 2 for x, y in zip(*found[label])):
                    rows['notFullyVisible'][label] += 1
            boxes = [found[x][1] for x in LABELS if x in found]
            rows['rowCounts'][len({b[1] for b in boxes})] += 1
            near = [b[0]-a[2] if b[1] < a[3]-2 else b[1]-a[3] for a, b in zip(boxes, boxes[1:])]
            rows['smallestGap'] = min(near+([rows['smallestGap']] if rows['smallestGap'] is not None else []))
        devices[role] = rows
        if len(rows['tasks']) != 8 or set(rows['tasks'].values()) != {'passed'}:
            problems.append(f'{role} tasks')
        if not rows['editorPages'] or rows['notFullyVisible'] or rows['smallestGap'] <= 2 or (role != 'phone' and set(rows['rowCounts']) != {1}):
            problems.append(f'{role} toolbar')
    if sha(package['hap']) != package['hapSHA256']:
        problems.append('package changed')
    old, new = files(base), files(package['source'])
    changed = sorted(n for n in {*old, *new} if old.get(n) != new.get(n))
    if changed != sorted(['AppScope/app.json5', plan['sourceFile']]):
        problems.append('other files changed')
    a, b = ((Path(r)/plan['sourceFile']).read_text(encoding='utf-8') for r in (base, package['source']))
    diff = list(difflib.unified_diff(a.splitlines(), b.splitlines(), 'a/'+plan['sourceFile'], 'b/'+plan['sourceFile'], lineterm='', n=1))
    if [line for line in diff if re.match(r'[-+]\s+Button\(|[-+]\s+\.onClick', line)]:
        problems.append('a button line changed')
    requests, replies = [read(p) for p in sorted(folder.glob('request-[0-9].json'))], []
    for number, request in enumerate(requests, 1):
        body = read(folder/f'reply-{number}/request.json')
        if hashlib.sha256(json.dumps(body, ensure_ascii=False).encode()).hexdigest() != request['bodySHA256'] or body['max_tokens'] > plan['maxOutputTokens']:
            problems.append(f'request {number} differs from its record')
        raw = read(folder/f'reply-{number}/response.json')
        replies.append(dict(finish=raw['choices'][0]['finish_reason'], usage=raw.get('usage'), model=raw.get('model')))
    pages = read(folder/f'pages-tasks-{last}.json')
    known, unexpected = set(read(folder/'baseline.json')['before']['findings']), []
    for page in pages:
        for c in page['checks']:
            if c['status'] in ('failed', 'review') and json.dumps([c['kind'], c['classification'], c['label']], ensure_ascii=False) not in known:
                unexpected.append([page['label'], c['classification'], c['label']])
    target = not problems                                 # buttons, spacing, rows, the 24 tasks, changed files and requests
    if unexpected:
        problems.append('new findings')
    if len(requests) != outcome['requests'] or (outcome['status'] == 'repaired') != (not problems):
        problems.append('outcome')
    result = dict(run=run, accepted=not problems, testedVersion=last, loopStatus=outcome['status'], toolbarAccepted=target, problems=problems, tasksPassed=sum(v == 'passed' for d in devices.values() for v in d['tasks'].values()), alignedPages=len(pages),
                  newFindings=unexpected, devices=devices, changedFiles=changed, diff=diff, replies=replies, handWrittenReplies=any('replay' in r for r in requests), hapSHA256=package['hapSHA256'])
    (HERE/f'{run}-judgement.json').write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'diff'}, ensure_ascii=False, indent=1))
    print('\n'.join(diff))


if __name__ == '__main__':
    main(sys.argv[1])
