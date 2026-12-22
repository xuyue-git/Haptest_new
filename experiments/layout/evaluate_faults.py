"""Score the faults package against fault-contract.json (written before any device run). No device or model access.

`matches_contract` uses only the geometry rules that existed before the run. `label_check` is reported apart: that check
was added after the phone run showed the F2 miss, so it must not be counted as a prediction.
"""
import hashlib
import json
from pathlib import Path
import sys

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from haprepair.consistency_discovery import compare_checkpoint
from haprepair.evidence import import_haptest
from haprepair.layout_consistency import ROLES, compare_layout, inspect_layout
from haprepair.layout_report import compare_labels, inspect_labels
from haprepair.native_scope import scope_application

BUNDLE = 'cn.lancenas.joplinhap.haptest20261217faults'
# The contract misquotes the F3 field's hint; the file stays as written before the run.
ON_SCREEN = {'搜索笔记标题或正文': '搜索笔记标题或内容'}
read = lambda p: json.loads(Path(p).read_text(encoding='utf-8'))


def page(role, name):
    """The last capture of the page is the one on which the walk's own wait condition held."""
    return sorted((HERE/f'native-faults-{role}/observations').glob(f'*-page-{name}'))[-1]/'native.json'


def main():
    contract = read(HERE/'fault-contract.json')
    haps = {read(HERE/f'native-faults-{r}/report.json')['hap_sha256'] for r in ROLES}
    assert len(haps) == 1, '三端不是同一个安装包'
    pages, rows = {}, []
    for name in ('main', 'search', 'settings', 'editor'):
        files = {r: page(r, name) for r in ROLES}
        raw = {r: read(f) for r, f in files.items()}
        content = compare_checkpoint(name, {r: dict(scope_application(v, import_haptest(v, 'faults'), BUNDLE), foreground_verified=True,
                                                    evidence='evidence.json', screenshot='native.png') for r, v in raw.items()})
        labels = {}
        for role in ROLES:
            with Image.open(files[role].with_name('native.png')) as opened:
                upright = opened.convert('RGB').transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            labels[role] = inspect_labels(upright, raw[role], inspect_layout(raw[role], BUNDLE))
        pages[name] = dict(labels=compare_labels(name, labels), files={r: dict(path=f.relative_to(HERE).as_posix(), sha256=hashlib.sha256(f.read_bytes()).hexdigest()) for r, f in files.items()},
                           layout=compare_layout(name, {r: inspect_layout(raw[r], BUNDLE) for r in ROLES}),
                           content=[dict(name=c['name'], status=c['status']) for c in content])
    for fault in contract['faults']:
        control = ON_SCREEN.get(fault['control'], fault['control'])
        mine = [c for c in pages[fault['page']]['layout'] if c['kind'] == 'layout' and c['label'] == control]
        actual = {r: [(c['actual'][r]['state'], [f['rule'] for f in c['actual'][r]['findings']]) for c in mine] for r in ROLES}
        hit = {r: any(s in ('fault', 'absent') for s, _ in actual[r]) for r in ROLES}
        want = {r: fault['expect'][r] == 'fault' for r in ROLES}
        rows.append(dict(id=fault['id'], control=fault['control'], cause=fault['cause'], expected=fault['expect'], actual=actual,
                         status=[c['status'] for c in mine], matches_contract=bool(mine) and hit == want,
                         label_check=[{r: v['state'] for r, v in c['actual'].items()} for c in pages[fault['page']]['labels']
                                      if c['status'] == 'failed' and c['label'] == control],
                         content_flags_control=[c['name'] for c in pages[fault['page']]['content'] if c['status'] != 'passed' and control in c['name']]))
    named = {(f['page'], ON_SCREEN.get(f['control'], f['control'])) for f in contract['faults']}
    other = [dict(page=n, kind=c['kind'], label=c['label'], status=c['status'], classification=c['classification'],
                  actual={r: (v['state'], [(f['rule'], f.get('by')) for f in v['findings']]) for r, v in c['actual'].items()} if c['kind'] == 'layout' else c['actual'])
             for n, p in pages.items() for c in p['layout'] if c['status'] in ('failed', 'error', 'review') and (n, c['label']) not in named]
    result = dict(hap_sha256=haps.pop(), contract_sha256=hashlib.sha256((HERE/'fault-contract.json').read_bytes()).hexdigest(),
                  analyzer_sha256=hashlib.sha256((ROOT/'haprepair/layout_consistency.py').read_bytes()).hexdigest(),
                  faults=rows, other_findings=other,
                  label_findings={n: [(c['label'], c['status'], c['classification'], {r: v['state'] for r, v in c['actual'].items()})
                                      for c in p['labels'] if c['status'] != 'passed'] for n, p in pages.items()},
                  content_not_passed={n: [c['name'] for c in p['content'] if c['status'] != 'passed'] for n, p in pages.items()},
                  counts={n: dict(controls=sum(c['kind'] == 'layout' for c in p['layout']), content=len(p['content'])) for n, p in pages.items()}, pages=pages)
    (HERE/'fault-results.json').write_text(json.dumps(result, ensure_ascii=False, indent=1)+'\n', encoding='utf-8')
    print(json.dumps({k: result[k] for k in ('faults', 'other_findings', 'label_findings', 'content_not_passed', 'counts')}, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
