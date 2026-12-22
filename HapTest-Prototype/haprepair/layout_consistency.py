"""Three-device layout comparison from recorded native geometry. No device or model access.

The content comparator deliberately ignores position and size. This separate layer
reads the same native dumps: `bounds` is what is on screen, `origBounds` is what the
app laid out. It reports one row per control, so one cause is not counted several times.
Not covered: ellipsis inside a text node, colour/contrast, fonts, images that fail to load,
and anything the native tree does not contain.
"""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import statistics

from .consistency_discovery import semantic_identity
from .evidence import import_haptest, rect_of
from .native_scope import scope_application

SCHEMA = 'native-layout-v1'
ROLES = ('phone', 'tablet', '2in1')
TOLERANCE = 2.0          # px; native dumps round shared edges by up to 1 px (e.g. 136/137)
OVERLAP = .10            # share of the smaller control
SIZE = .25               # allowed deviation after removing each device's own scale
SCROLLERS = frozenset(('Scroll', 'List', 'Grid', 'WaterFlow', 'Swiper'))
MODALS = frozenset(('AlertDialog', 'Dialog', 'ActionSheet', 'SheetPage', 'ModalPage', 'Popup', 'Menu', 'MenuWrapper',
                    'SelectMenu', 'SelectOverlay', 'Toast'))
SELECTION = frozenset(('SelectMenu', 'SelectOverlay'))   # the system's cut/copy menu, not application content
SIZED = frozenset(('Button', 'TextInput', 'Toggle', 'Checkbox', 'Radio', 'Select', 'Search'))
KEYBOARD = 'com.huawei.hmos.inputmethod'
EDGES = ('left', 'top', 'right', 'bottom')


def _box(attributes, field):
    try:
        rect = rect_of({'bounds': attributes.get(field)})
    except (TypeError, ValueError):
        return None
    return rect and (rect['x'], rect['y'], rect['x'] + rect['width'], rect['y'] + rect['height'])


def _lost(outer, inner):
    """Pixels of `outer` missing from `inner`, by edge."""
    gaps = dict(zip(EDGES, (inner[0]-outer[0], inner[1]-outer[1], outer[2]-inner[2], outer[3]-inner[3])))
    return {edge: round(gap) for edge, gap in gaps.items() if gap > TOLERANCE}


def _shared(a, b):
    width, height = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return width * height if width > TOLERANCE and height > TOLERANCE else 0


def _area(box):
    return max(0, box[2]-box[0]) * max(0, box[3]-box[1])


def _label(node):
    context = node.get('comparison_context') or {}
    labels = ' / '.join(row['text'] or row['description'] for row in context.get('labels', []))
    return node.get('text') or node.get('description') or context.get('hint') or labels or \
        (context['parent_label'] + ' 内控件' if context.get('parent_label') else node.get('type') or '未命名控件')


def _opaque(attributes):
    color = attributes.get('backgroundColor', '')
    return attributes.get('type') in ('Image', 'Web', 'Video', 'XComponent') or \
        len(color) == 9 and color[0] == '#' and int(color[1:3], 16) >= 0x80


def inspect_layout(raw: dict, bundle: str) -> dict:
    """Measure one screen. Every finding names its rule and the pixels behind it."""
    scoped = scope_application(raw, import_haptest(raw, SCHEMA), bundle)
    nodes = {node['path']: node for node in scoped['nodes']}
    attributes, children = {}, {}

    def walk(current, path):
        attributes[path], children[path] = current.get('attributes', {}), []
        for index, child in enumerate(current.get('children', [])):
            children[path].append(f'{path}/{index}')
            walk(child, children[path][-1])
    walk(raw, 'root')
    windows = [p for p in children['root'] if attributes[p].get('bundleName') == bundle]
    if len(windows) != 1 or not _box(attributes[windows[0]], 'bounds'):
        raise ValueError('需要唯一且有边界的应用窗口')
    window = _box(attributes[windows[0]], 'bounds')
    full_window = _box(attributes[windows[0]], 'origBounds') or window   # a docked keyboard shortens `bounds`
    seen = {p: _box(attributes[p], 'bounds') for p in nodes}
    laid = {p: _box(attributes[p], 'origBounds') or seen[p] for p in nodes}
    keyboard = next((box for p in children['root'] if attributes[p].get('bundleName') == KEYBOARD
                     for box in [_box(attributes[p], 'bounds')]
                     if box and _shared(box, full_window) and box[2]-box[0] >= .9*(full_window[2]-full_window[0])), None)

    def ancestors(path):
        while '/' in path:
            path = path.rsplit('/', 1)[0]
            yield path

    def related(a, b):
        return a == b or a.startswith(b + '/') or b.startswith(a + '/')

    def modal(path):
        return next((p for p in (path, *ancestors(path)) if attributes[p].get('type') in MODALS), None)

    def above(a, b):
        """Whether `a` is painted after `b`: zIndex, then child order, below their common ancestor."""
        left, right = a.split('/'), b.split('/')
        depth = next(i for i, (x, y) in enumerate(zip(left, right)) if x != y)

        def order(parts):
            z = attributes['/'.join(parts[:depth+1])].get('zIndex') or 0
            return float(z), int(parts[depth])
        return order(left) > order(right)

    scrollers = {}
    for path in nodes:
        if attributes[path].get('type') in SCROLLERS and seen[path]:
            content = [laid[c] for c in children[path] if c in nodes and laid[c]]
            extent = content and (min(b[0] for b in content), min(b[1] for b in content),
                                  max(b[2] for b in content), max(b[3] for b in content))
            hidden = _lost(extent, seen[path]) if extent else {}
            if attributes[path].get('type') != 'Scroll':
                # Lists scroll along the direction their items are stacked; overflow across it is not reachable.
                sideways = any(b[0] >= a[2]-TOLERANCE for a, b in zip(content, content[1:]))
                hidden = {edge: gap for edge, gap in hidden.items() if (edge in ('left', 'right')) == sideways}
            scrollers[path] = hidden
    subjects = []
    for path, node in nodes.items():
        if not (node.get('text') or node.get('description') or node.get('clickable')) or node.get('visible') is False:
            continue
        if any(attributes[p].get('type') in SELECTION for p in (path, *ancestors(path))):
            continue
        subject = dict(path=path, identity=semantic_identity(node), label=_label(node), type=node.get('type', ''),
                       clickable=node.get('clickable') is True, box=seen[path], laid_out=laid[path],
                       scroller=next((p for p in ancestors(path) if p in scrollers), None),
                       state='visible', hidden_px={}, findings=[])
        subjects.append(subject)
        box, full = seen[path], laid[path]
        if not box:
            subject['state'] = 'unreadable'
            continue
        lost = _lost(full, box)
        if attributes[path].get('type') in MODALS and not _lost(full_window, full):
            # A full-screen dialog backdrop extends under the status bar by design.
            lost = {edge: gap for edge, gap in lost.items() if abs(window[EDGES.index(edge)]-box[EDGES.index(edge)]) > TOLERANCE}
        if lost and keyboard and set(lost) <= {'top', 'bottom'}:
            subject.update(state='keyboard', hidden_px=lost)
            continue
        scrolled = {}
        for edge, gap in lost.items():
            index = EDGES.index(edge)
            if any(p in scrollers and edge in scrollers[p] and abs(seen[p][index]-box[index]) <= TOLERANCE for p in ancestors(path)):
                scrolled[edge] = gap
        fault = {edge: gap for edge, gap in lost.items() if edge not in scrolled}
        if fault:
            outside = any(abs(window[EDGES.index(edge)]-box[EDGES.index(edge)]) <= TOLERANCE for edge in fault)
            subject['findings'].append(dict(rule='outside-window' if outside else 'clipped', hidden_px=fault))
        elif scrolled:
            subject.update(state='partly-scrolled', hidden_px=scrolled)
        elif min(box[2]-box[0], box[3]-box[1]) <= TOLERANCE:
            subject['findings'].append(dict(rule='collapsed', width=round(box[2]-box[0]), height=round(box[3]-box[1])))
    visible = [s for s in subjects if s['box'] and _area(s['box'])]
    for subject in visible:
        path, box = subject['path'], subject['box']
        for other in visible:
            share = _shared(box, other['box']) / min(_area(box), _area(other['box']))
            if (share >= OVERLAP and not related(path, other['path']) and modal(path) == modal(other['path'])
                    and above(other['path'], path)):
                subject['findings'].append(dict(rule='overlap', by=other['label'], share=round(share, 3)))
        for path2 in nodes:
            if (seen[path2] and not related(path, path2) and _opaque(attributes[path2])
                    and _shared(box, seen[path2]) / _area(box) >= OVERLAP and modal(path) == modal(path2)
                    and not any(s['path'] == path2 for s in visible) and above(path2, path)):
                subject['findings'].append(dict(rule='covered', by=attributes[path2].get('type', ''),
                                                share=round(_shared(box, seen[path2]) / _area(box), 3)))
                break
    for subject in subjects:
        if subject['findings']:
            subject['state'] = 'fault'
    return dict(window=window, keyboard=keyboard, subjects=subjects,
                scrollers=[dict(path=p, hidden_px=hidden) for p, hidden in scrollers.items()])


def _scrolled_out(subject, reference, scroller, current):
    """Whether hidden scroll content can be this control: right place, and enough room for it."""
    here = {}
    for item in current['subjects']:
        here.setdefault(item['identity'], item)
    peers = [(p, here[p['identity']]) for p in reference['subjects'] if p['scroller'] == subject['scroller'] and p is not subject
             and p['laid_out'] and p['identity'] in here and here[p['identity']]['scroller'] == scroller['path']
             and here[p['identity']]['laid_out']]
    box = subject['laid_out']
    if not peers or not box:
        return False
    for edge, hidden in scroller['hidden_px'].items():
        low, high = (0, 2) if edge in ('left', 'right') else (1, 3)
        if edge in ('right', 'bottom'):
            beyond = any(p['laid_out'][low] >= box[high]-TOLERANCE and q['state'] == 'visible' for p, q in peers)
        else:
            beyond = any(p['laid_out'][high] <= box[low]+TOLERANCE and q['state'] == 'visible' for p, q in peers)
        ratios = [(q['laid_out'][high]-q['laid_out'][low]) / (p['laid_out'][high]-p['laid_out'][low]) for p, q in peers
                  if p['laid_out'][high] > p['laid_out'][low]]
        if not beyond and ratios and hidden >= .8 * (box[high]-box[low]) * statistics.median(ratios):
            return True
    return False


def _absence(identity, role, screens):
    """Explain a missing control only from recorded scroll or keyboard geometry."""
    for other in ROLES:
        for subject in screens[other]['subjects']:
            if subject['identity'] == identity and subject['scroller']:
                for scroller in screens[role]['scrollers']:
                    if scroller['hidden_px'] and _scrolled_out(subject, screens[other], scroller, screens[role]):
                        return dict(state='scrolled-out', hidden_px=scroller['hidden_px'], findings=[])
    return dict(state='behind-keyboard' if screens[role]['keyboard'] else 'absent', hidden_px={}, findings=[])


SEVERITY = ('unreadable', 'fault', 'absent', 'keyboard', 'behind-keyboard', 'scrolled-out', 'partly-scrolled', 'visible')


def compare_layout(label: str, screens: dict) -> list[dict]:
    """One row per control, plus one order row and one relative-size row per page."""
    if set(screens) != set(ROLES):
        raise ValueError('需要三端各自的实际布局')
    groups = {role: defaultdict(list) for role in ROLES}
    for role in ROLES:
        for subject in screens[role]['subjects']:
            groups[role][subject['identity']].append(subject)
    checks = []

    def emit(kind, name, status, classification, actual, detail):
        digest = hashlib.sha256(json.dumps([SCHEMA, label, kind, name, len(checks)], ensure_ascii=False).encode()).hexdigest()[:20]
        checks.append(dict(id=digest, page=label, kind=kind, label=name, status=status, classification=classification,
                           actual=actual, detail=detail))

    for identity in sorted({i for group in groups.values() for i in group}):
        counts = {role: len(groups[role][identity]) for role in ROLES}
        actual = {}
        for role in ROLES:
            members = groups[role][identity]
            rows = [dict(state=s['state'], hidden_px=s['hidden_px'], findings=s['findings']) for s in members]
            if len(members) < max(counts.values()):
                rows.append(_absence(identity, role, screens))
            actual[role] = min(rows, key=lambda row: SEVERITY.index(row['state']))
            if max(counts.values()) > 1:
                actual[role]['count'] = counts[role]
        states = {role: row['state'] for role, row in actual.items()}
        name = next(groups[role][identity][0]['label'] for role in ROLES if groups[role][identity])
        faults = [role for role in ROLES if states[role] == 'fault']
        if 'unreadable' in states.values():
            verdict = 'error', 'insufficient_evidence', '控件边界缺失或无效，不能判定'
        elif faults:
            verdict = ('failed', 'shared_layout_issue', '三端出现同类布局问题，不属于跨端差异') if len(faults) == 3 else \
                ('failed', 'cross_device_layout_difference', '仅部分设备出现布局问题，需对照截图确认')
        elif 'absent' in states.values():
            verdict = 'failed', 'absent', '部分设备没有该控件，且没有滚动或键盘证据可以解释；内容比较会报告同一控件'
        elif {'keyboard', 'behind-keyboard'} & set(states.values()):
            verdict = 'info', 'covered_by_keyboard', '软键盘展开时的正常遮挡，不按缺陷计'
        elif {'scrolled-out', 'partly-scrolled'} & set(states.values()):
            verdict = ('passed', 'consistent', '三端都需要滚动') if 'visible' not in states.values() else \
                ('review', 'needs_scroll_on_some_devices', '部分设备要滚动才能看到；可能是正常适配，也可能不易发现，由人判断')
        else:
            verdict = 'passed', 'consistent', '三端均完整可见'
        emit('layout', name, verdict[0], verdict[1], actual, verdict[2])

    unique = {i: {role: groups[role][i][0] for role in ROLES} for i in groups['phone']
              if all(len(groups[role][i]) == 1 and groups[role][i][0]['laid_out'] for role in ROLES)}

    def relation(a, b):
        a, b = a['laid_out'], b['laid_out']
        if a[3] <= b[1]+TOLERANCE or b[3] <= a[1]+TOLERANCE:
            return 'above' if a[3] <= b[1]+TOLERANCE else 'below'
        return 'left' if a[2] <= b[0]+TOLERANCE else 'right' if b[2] <= a[0]+TOLERANCE else None
    inverted, names = [], sorted(unique)
    for index, first in enumerate(names):
        for second in names[index+1:]:
            found = {role: relation(unique[first][role], unique[second][role]) for role in ROLES}
            if {'above', 'below'} <= set(found.values()) or {'left', 'right'} <= set(found.values()):
                inverted.append(dict(first=unique[first]['phone']['label'], second=unique[second]['phone']['label'], relation=found))
    emit('order', '控件先后顺序', 'failed' if inverted else 'passed',
         'cross_device_layout_difference' if inverted else 'consistent', inverted,
         '只报告严格的上下或左右颠倒；上下排改为并排不算')

    heights = {i: {role: s['laid_out'][3]-s['laid_out'][1] for role, s in row.items()} for i, row in unique.items()
               if row['phone']['type'] in SIZED and all(s['laid_out'][3] > s['laid_out'][1] for s in row.values())}
    if len(heights) < 3:
        emit('size', '控件相对高度', 'info', 'insufficient_evidence', [], '可比较的按钮或输入框少于 3 个，无法估计设备缩放')
        return checks
    scale = {role: statistics.median(h[role]/h['phone'] for h in heights.values()) for role in ROLES}
    odd = []
    for identity, row in heights.items():
        normal = {role: row[role]/scale[role] for role in ROLES}
        middle = statistics.median(normal.values())
        roles = {role: round(value/middle, 3) for role, value in normal.items() if abs(value/middle-1) > SIZE}
        if roles:
            odd.append(dict(label=unique[identity]['phone']['label'], relative_height=roles))
    emit('size', '控件相对高度', 'failed' if odd else 'passed', 'cross_device_layout_difference' if odd else 'consistent', odd,
         '先用全部按钮和输入框的中位比例消除设备缩放，再找单独变大或变小的控件')
    return checks


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_layout_report(directory) -> dict:
    """Derive a layout report from a finished content report without changing that report."""
    directory = Path(directory)
    report = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
    if report.get('verdict') not in ('passed', 'failed'):
        raise ValueError('三端采集尚未完成')
    bundle, hashes, points = report['application']['bundle'], report['evidence_hashes'], []
    for point in report['checkpoints']:
        screens, evidence = {}, {}
        for role in ROLES:
            native = (directory / point['observations'][role]['evidence']).with_name('native.json').resolve()
            relative = native.relative_to(directory.resolve()).as_posix()
            if hashes.get(relative) != _sha(native):
                raise ValueError('原始层级与报告绑定不符')
            screens[role] = inspect_layout(json.loads(native.read_text(encoding='utf-8')), bundle)
            evidence[role] = dict(native=relative, screenshot=point['observations'][role]['screenshot'])
        points.append(dict(id=point['id'], label=point['label'], evidence=evidence, checks=compare_layout(point['label'], screens)))
    rows = [c for p in points for c in p['checks']]
    count = {s: sum(c['status'] == s for c in rows) for s in ('passed', 'failed', 'review', 'info', 'error')}
    return dict(schema=SCHEMA, report_sha256=_sha(directory / 'report.json'), analyzer_sha256=_sha(__file__),
                controls=sum(c['kind'] == 'layout' for c in rows), counts=count, checkpoints=points,
                verdict='error' if count['error'] else 'failed' if count['failed'] else 'review' if count['review'] else 'passed',
                scope='只比较已采集页面的几何；不含文字省略、颜色、字体和图片加载，也不代表全部页面')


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
