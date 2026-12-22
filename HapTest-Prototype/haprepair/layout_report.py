"""The layout report shown after a run: native geometry, touching buttons, and whether button labels were really painted.

A button squeezed by its parent stays inside the window and keeps its full text in the native tree, so neither the
content comparison nor the geometry rules can see that its label is gone. This reads the recorded screenshot instead.
Only native buttons are measured. Ellipsis in long text, colour contrast, fonts and failed images are not covered.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path
import unicodedata

from PIL import Image, ImageChops, ImageDraw

from . import layout_consistency, layout_spacing
from .layout_consistency import ROLES

NAMES = dict(zip(ROLES, ('手机', '平板', '电脑')))
NARROW = frozenset('Iil1|!.,:;\'`·-_…“”"()[]')   # a correct glyph can be as thin as a defect
CONTRAST = 60          # channel difference that counts as paint on the button's own colour
PER_EM = .15           # painted width per character, in button heights; intact real buttons measured .29 or more
FLOOR = .12
SCOPE = '只比较已采集页面的几何、按钮是否紧贴，以及按钮文字是否画出；不含正文省略、颜色、字体和图片加载，也不代表全部页面'


def _ems(text):
    return sum(1 if unicodedata.east_asian_width(c) in 'WF' else .5 for c in text if not c.isspace())


def painted_label(crop, text, declared):
    """`missing` needs the button's own colour on screen; otherwise the screenshot may predate the tree."""
    if not set(text) - NARROW - {' '}:
        return dict(state='not-measured', ink_width=None)
    crop, (width, height) = crop.convert('RGB'), crop.size
    inset = max(2, round(.06*height))
    if min(width, height) <= 2*inset+2:
        return dict(state='not-measured', ink_width=None)
    inside, sentinel = Image.new('L', crop.size, 0), (1, 2, 3)
    ImageDraw.Draw(inside).rounded_rectangle((inset, inset, width-1-inset, height-1-inset), (min(width, height)-2*inset)/2, fill=255)
    colours = Image.composite(crop, Image.new('RGB', crop.size, sentinel), inside).getcolors(width*height)
    base = max((row for row in colours if row[1] != sentinel), default=(0, sentinel))[1]
    red, green, blue = ImageChops.difference(crop, Image.new('RGB', crop.size, base)).split()
    ink = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda v: 255 if v > CONTRAST else 0)
    box = ImageChops.multiply(ink, inside).getbbox()
    share = round((box[2]-box[0])/height, 3) if box else 0.0
    if share >= max(FLOOR, PER_EM*_ems(text)):
        return dict(state='painted', ink_width=share)
    same = len(declared or '') == 9 and int(declared[1:3], 16) >= 0xF0 and \
        all(abs(int(declared[i:i+2], 16)-value) <= 8 for i, value in zip((3, 5, 7), base))
    return dict(state='missing' if same else 'unconfirmed', ink_width=share)


def inspect_labels(image, raw, screen):
    """`image` is upright; the recorded emulator captures are stored upside down."""
    root = layout_consistency._box(raw['attributes'], 'bounds')
    if not root or image.size != (round(root[2]-root[0]), round(root[3]-root[1])):
        raise ValueError('截图尺寸与控件树不符')
    rows = []
    for subject in screen['subjects']:
        if subject['type'] != 'Button' or subject['state'] != 'visible':
            continue
        node = raw
        for index in subject['path'].split('/')[1:]:
            node = node['children'][int(index)]
        text = node['attributes'].get('text', '')
        rows.append(dict(identity=subject['identity'], label=subject['label'],
                         **painted_label(image.crop([round(v) for v in subject['box']]), text, node['attributes'].get('backgroundColor'))))
    return rows


def compare_labels(page, screens):
    """One row per button whose label is not shown, or one passed row for the page."""
    found = {}
    for role in ROLES:
        for row in screens[role]:
            item = found.setdefault(row['identity'], dict(label=row['label'], actual={}))
            worst = item['actual'].get(role)
            if not worst or ('missing', 'unconfirmed').count(row['state']) > ('missing', 'unconfirmed').count(worst['state']):
                item['actual'][role] = dict(state=row['state'], ink_width=row['ink_width'])
    checks = []

    def emit(name, status, classification, actual, detail):
        digest = hashlib.sha256(json.dumps(['button-label-v1', page, name, len(checks)], ensure_ascii=False).encode()).hexdigest()[:20]
        checks.append(dict(id=digest, page=page, kind='label', label=name, status=status, classification=classification, actual=actual, detail=detail))
    for identity, item in sorted(found.items()):
        missing = [r for r in ROLES if item['actual'].get(r, {}).get('state') == 'missing']
        unsure = [r for r in ROLES if item['actual'].get(r, {}).get('state') == 'unconfirmed']
        unseen = [r for r in ROLES if item['actual'].get(r, {}).get('state') not in ('missing', 'painted')]
        if missing:
            scope = 'scope_undetermined' if unseen else 'shared_layout_issue' if len(missing) == 3 else 'cross_device_layout_difference'
            emit(item['label'], 'failed', scope, item['actual'],
                 '、'.join(NAMES[r] for r in missing) + '的按钮上看不到完整文字，控件树里仍有文字'
                 + ('；' + '、'.join(NAMES[r] for r in unseen) + '证据不足，不能判断是否三端共有' if unseen else ''))
        elif unsure:
            emit(item['label'], 'info', 'insufficient_evidence', item['actual'],
                 '、'.join(NAMES[r] for r in unsure) + '的截图里没有找到这个按钮，可能是截图失败或与控件树不同步')
    if found and not checks:
        emit('按钮文字', 'passed', 'consistent', {}, '已测按钮的文字都画出来了')
    return checks


def build_layout_report(directory) -> dict:
    directory = Path(directory)
    result = layout_consistency.build_layout_report(directory)
    report = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
    for point in result['checkpoints']:
        labels, spacing = {}, {}
        for role in ROLES:
            evidence = point['evidence'][role]
            raw = json.loads((directory / evidence['native']).read_text(encoding='utf-8'))
            screenshot = directory / evidence['screenshot']
            if report['evidence_hashes'].get(Path(evidence['screenshot']).as_posix()) != layout_consistency._sha(screenshot):
                raise ValueError('截图与报告绑定不符')
            with Image.open(screenshot) as opened:
                upright = opened.convert('RGB').transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            screen = layout_consistency.inspect_layout(raw, report['application']['bundle'])
            labels[role], spacing[role] = inspect_labels(upright, raw, screen), layout_spacing.inspect_spacing(raw, screen)
        point['checks'] += compare_labels(point['label'], labels) + layout_spacing.compare_spacing(point['label'], spacing)
    rows = [c for p in result['checkpoints'] for c in p['checks']]
    count = Counter(c['status'] for c in rows)
    result['counts'] = {s: count[s] for s in ('passed', 'failed', 'review', 'info', 'error')}
    result.update(scope=SCOPE, label_checker_sha256=layout_consistency._sha(__file__), spacing_checker_sha256=layout_consistency._sha(layout_spacing.__file__),
                  verdict=next((s for s in ('error', 'failed', 'review') if count[s]), 'passed'))
    return result


def write_layout_report(directory) -> dict:
    result = build_layout_report(directory)
    (Path(directory) / 'layout.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return result


def read_layout_report(directory) -> dict:
    """Return the saved report only if recomputing it gives the same result."""
    saved = json.loads((Path(directory) / 'layout.json').read_text(encoding='utf-8'))
    if saved != json.loads(json.dumps(build_layout_report(directory))):
        raise ValueError('布局报告与原始证据重算结果不符')
    return saved


if __name__ == '__main__':
    import sys
    for target in sys.argv[1:]:
        value = write_layout_report(target)
        print(target, value['verdict'], value['controls'], json.dumps(value['counts']))
