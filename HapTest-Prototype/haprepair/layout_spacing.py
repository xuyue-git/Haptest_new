"""Buttons that touch each other, from the same recorded native geometry. No device or model access.

Added after a generated patch kept every button visible but dropped the gap between them, which no earlier rule looked at.
Only native buttons with their own visible fill are judged: list and menu rows normally share an edge. The rule cannot
know whether a segmented control was intended, so it asks for a person's judgement and never calls it a defect.
Not covered: spacing that is merely smaller than before, transparent or outlined buttons, spacing to other control types.
"""
import hashlib
import json

from .layout_consistency import MODALS, OVERLAP, ROLES, TOLERANCE, _area, _opaque, _shared

NAMES = dict(zip(ROLES, ('手机', '平板', '电脑')))


def inspect_spacing(raw: dict, screen: dict) -> dict:
    """Fully visible filled buttons of one screen and the pairs whose edges meet (gap in pixels, negative when slightly overlapping)."""
    buttons = []
    for subject in screen['subjects']:
        if subject['type'] != 'Button' or subject['state'] != 'visible':
            continue
        node, layer, path = raw, None, 'root'
        for index in subject['path'].split('/')[1:]:
            node, path = node['children'][int(index)], f'{path}/{index}'
            layer = path if node['attributes'].get('type') in MODALS else layer
        if _opaque(node['attributes']):
            buttons.append(dict(identity=subject['identity'], label=subject['label'], path=subject['path'], layer=layer, box=subject['box']))
    pairs = []
    for index, first in enumerate(buttons):
        for second in buttons[index+1:]:
            a, b = first['box'], second['box']
            across, down = max(b[0]-a[2], a[0]-b[2]), max(b[1]-a[3], a[1]-b[3])
            nested = first['path'].startswith(second['path']+'/') or second['path'].startswith(first['path']+'/')
            if (first['layer'] != second['layer'] or nested or max(across, down) > TOLERANCE or min(across, down) >= -TOLERANCE
                    or _shared(a, b) / min(_area(a), _area(b)) >= OVERLAP):      # a real overlap has its own rule
                continue
            pairs.append(dict(first=first['identity'], second=second['identity'], gap_px=round(max(across, down)),
                              direction='horizontal' if across >= down else 'vertical'))
    return dict(buttons=[{k: b[k] for k in ('identity', 'label')} for b in buttons], pairs=pairs)


def compare_spacing(page: str, screens: dict) -> list[dict]:
    """One row per group of touching buttons, or one passed row when there was something to compare."""
    if set(screens) != set(ROLES):
        raise ValueError('需要三端各自的实际布局')
    group, names = {}, {}

    def find(item):
        while group.setdefault(item, item) != item:
            item = group[item]
        return item
    for role in ROLES:
        for button in screens[role]['buttons']:
            names.setdefault(button['identity'], button['label'])
        for pair in screens[role]['pairs']:
            group[find(pair['second'])] = find(pair['first'])
    members = {}
    for identity in names:                                  # reading order of the first device that shows the button
        if identity in group:
            members.setdefault(find(identity), []).append(identity)
    checks = []

    def emit(label, status, classification, actual, detail):
        digest = hashlib.sha256(json.dumps(['button-spacing-v1', page, label, len(checks)], ensure_ascii=False).encode()).hexdigest()[:20]
        checks.append(dict(id=digest, page=page, kind='spacing', label=label, status=status, classification=classification, actual=actual, detail=detail))
    for group_members in members.values():
        actual = {}
        for role in ROLES:
            shown = sum(b['identity'] in group_members for b in screens[role]['buttons'])
            pairs = [p for p in screens[role]['pairs'] if p['first'] in group_members]
            actual[role] = dict(state='touching' if pairs else 'separate' if shown > 1 else 'not-measured', buttons=shown, touching_pairs=len(pairs))
        touching = [r for r in ROLES if actual[r]['state'] == 'touching']
        unseen = [r for r in ROLES if actual[r]['state'] == 'not-measured']
        scope = 'shared_layout_issue' if len(touching) == 3 else 'scope_undetermined' if unseen else 'cross_device_layout_difference'
        emit('、'.join(names[m] for m in group_members), 'review', scope, actual,
             '、'.join(NAMES[r] for r in touching) + '的这些按钮紧贴在一起，没有间距。若不是有意做成连续按钮，可能是间距丢失'
             + ('；' + '、'.join(NAMES[r] for r in unseen) + '可比较的按钮不足两个' if unseen else ''))
    if not checks and any(len(screens[r]['buttons']) > 1 for r in ROLES):
        emit('按钮间距', 'passed', 'consistent', {}, '已测按钮之间都有间距')
    return checks
