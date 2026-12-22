"""Pure, conservative native evidence comparison; no device or model access.

Identity is an observed stable ID or a unique complete type/label tuple. Unlabeled
controls may use verified descendant labels or native hints for comparison only. Geometry and
structural paths never establish identity. Navigation is a bounded heuristic,
not a claim that all application pages or business behavior were exercised.
"""
import copy
import hashlib
import json
import re
from collections import defaultdict

ROLES = frozenset(('phone', 'tablet', '2in1'))


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def semantic_identity(node: dict) -> str:
    key, match = node.get('key', ''), node.get('match', '')
    if match == 'ambiguous-id':
        return 'id:' + key.split('@')[0]
    if key and match in ('id', 'stable-id', 'resource-id') and not re.match(r'^(root|N)(/|$)', key):
        return 'id:' + key
    context = node.get('comparison_context')
    if (match == 'structural-path' and node.get('clickable') is True
            and not node.get('text') and not node.get('description')
            and isinstance(context, dict)):
        if (context.get('rule') == 'visible-native-hint-v1'
                and isinstance(context.get('hint'), str) and context['hint'].strip()):
            return 'hint:' + json.dumps([node.get('type', ''), context['hint']], ensure_ascii=False)
        if (context.get('rule') == 'unique-parent-control-v1'
                and isinstance(context.get('parent_semantic'), str) and context['parent_semantic']
                and isinstance(context.get('parent_label'), str) and context['parent_label']):
            return 'parent:' + json.dumps([context['parent_semantic'], node.get('type', '')], ensure_ascii=False)
        if (context.get('rule') == 'visible-descendant-labels-v1'
                and isinstance(context.get('labels'), list) and context['labels']
                and all(isinstance(label, dict) and set(label) == {'text', 'description'}
                    and all(isinstance(v, str) for v in label.values()) and any(label.values())
                    for label in context['labels'])):
            return 'descendants:' + json.dumps([node.get('type', ''), context['labels']], ensure_ascii=False)
    return 'label:' + json.dumps([node.get('type', ''), node.get('text', ''),
                                 node.get('description', '')], ensure_ascii=False)


def semantic_label(node: dict, semantic: str) -> str:
    if node.get('comparison_only'):
        if node['comparison_context'].get('rule') == 'unique-parent-control-v1':
            return node['comparison_context']['parent_label'] + ' 内唯一交互子控件 ' + node['type']
        if 'hint' in node['comparison_context']:
            return node['comparison_context']['hint']
        return ' / '.join(label['text'] or label['description']
                          for label in node['comparison_context']['labels'])
    return node.get('text') or node.get('description') or semantic


def inspect_ui(evidence: dict) -> dict:
    """Return unique semantic anchors and explicit omissions/errors."""
    errors, grouped = [], defaultdict(list)
    if not isinstance(evidence, dict):
        evidence = {}
    if evidence.get('foreground_verified') is not True:
        errors.append('未验证应用前台身份')
    for field in ('evidence', 'screenshot'):
        if not isinstance(evidence.get(field), str) or not evidence[field].strip():
            errors.append('缺少实际证据路径：' + field)
    nodes = evidence.get('nodes', [])
    if not isinstance(nodes, list):
        nodes = []
        errors.append('原生节点列表无效')
    meaningful = [n for n in nodes if isinstance(n, dict) and
                  (n.get('text') or n.get('description') or n.get('clickable'))]
    if not meaningful:
        errors.append('没有实际可比较的原生内容或控件')
    key_counts = defaultdict(int)
    for node in meaningful:
        if node.get('key'):
            key_counts[node['key']] += 1
    for node in meaningful:
        grouped[semantic_identity(node)].append(node)
    anchors, ambiguous, text_counts, omitted = {}, [], {}, []
    for semantic, members in sorted(grouped.items()):
        collision = (len(members) != 1 or members[0].get('match') == 'ambiguous-id' or
                     key_counts[members[0].get('key')] > 1)
        comparison_only = semantic.startswith(('descendants:', 'hint:', 'parent:'))
        if not semantic.startswith('id:') and not comparison_only and not any(n.get('text') or n.get('description') for n in members):
            omitted.extend({'node': n, 'reason': '无稳定身份或标签，不推断控件对应关系'} for n in members)
            continue
        if not any(n.get('clickable') for n in members) and (collision or not semantic.startswith('id:')):
            for n in members:
                content = [n.get('text', ''), n.get('description', '')]
                token = 'content:' + json.dumps(content, ensure_ascii=False)
                entry = text_counts.setdefault(token, {'text': content[0], 'description': content[1], 'count': 0})
                entry['count'] += 1
            continue
        if collision:
            ambiguous.append({'semantic': semantic, 'nodes': members, 'reason': '重复或不唯一的身份'})
            continue
        node = members[0]
        selector = {} if comparison_only else {'key': node['key']} if semantic.startswith('id:') else {
            k: node[k] for k in ('type', 'text', 'description') if node.get(k)}
        anchors[semantic] = dict(node, selector=selector)
        if comparison_only:
            anchors[semantic]['comparison_only'] = True
    fingerprint = _digest({'anchors': {k: {f: n.get(f) for f in ('text', 'description', 'enabled', 'visible')}
                           for k, n in anchors.items()}, 'text_counts': text_counts})
    return {'anchors': anchors, 'fingerprint': fingerprint, 'ambiguous': ambiguous,
            'text_counts': text_counts,
            'errors': errors, 'coverage': {'observed_nodes': len(nodes),
                'meaningful_nodes': len(meaningful), 'unique_anchors': len(anchors),
                'comparison_only_anchors': sum(n.get('comparison_only') is True for n in anchors.values()),
                'ambiguous_groups': len(ambiguous), 'text_count_groups': len(text_counts),
                'omitted_controls': omitted, 'layout_compared': False}}


def compare_checkpoint(label: str, observations: dict) -> list[dict]:
    """Compare union of real content; missing/ambiguous evidence never passes."""
    observations = observations if isinstance(observations, dict) else {}
    inspected = {role: inspect_ui(ev) for role, ev in observations.items()}
    evidence = {role: {k: ev.get(k) for k in ('evidence', 'screenshot')}
                for role, ev in observations.items() if isinstance(ev, dict)}
    checks = []

    def emit(semantic, kind, name, status, actual, detail):
        checks.append({'id': _digest([label, semantic, kind])[:20], 'name': label + '：' + name,
                       'status': status, 'kind': kind, 'detail': detail,
                       'evidence': evidence, 'actual': actual,
                       'needs_review': status == 'failed',
                       'classification': ('observed_difference' if status == 'failed' else
                                          'insufficient_evidence' if status == 'error' else 'consistent')})

    invalid = {role: data['errors'] for role, data in inspected.items() if data['errors']}
    if set(observations) != ROLES:
        invalid['_roles'] = ['需要三个独立角色的实际观测']
    if invalid:
        emit('coverage', 'coverage', '实际证据完整性', 'error', invalid, '缺少观测或证据，不能判定一致')
    ambiguous = {r: d['ambiguous'] for r, d in inspected.items() if d['ambiguous']}
    if ambiguous:
        emit('ambiguity', 'ambiguity', '控件身份唯一性', 'error', ambiguous, '重复身份未合并，未判为通过')
    omissions = {r: d['coverage']['omitted_controls'] for r, d in inspected.items()
                 if d['coverage']['omitted_controls']}
    if omissions:
        emit('omissions', 'coverage_omission', '未对齐的无标签控件', 'error', omissions,
             '这些控件未探索且不能逐项断言；独立可识别内容仍可比较，不代表全应用覆盖')
    contents = sorted({s for d in inspected.values() for s in d['text_counts']})
    # A duplicate in one role promotes matching noninteractive singletons in
    # other roles to a count comparison too; never invent per-instance pairing.
    for data in inspected.values():
        for anchor, node in list(data['anchors'].items()):
            token = 'content:' + json.dumps([node.get('text', ''), node.get('description', '')], ensure_ascii=False)
            if not node.get('clickable') and token in contents:
                entry = data['text_counts'].setdefault(token, {'text': node.get('text', ''),
                    'description': node.get('description', ''), 'count': 0})
                entry['count'] += 1
                del data['anchors'][anchor]
    for semantic in contents:
        counts = {r: d['text_counts'].get(semantic, {}).get('count', 0) for r, d in inspected.items()}
        content = next(d['text_counts'][semantic] for d in inspected.values() if semantic in d['text_counts'])
        emit(semantic, 'text_count', '文本出现次数「' + (content['text'] or content['description']) + '」',
             'error' if invalid else 'passed' if len(set(counts.values())) == 1 else 'failed', counts,
             '仅比较完整非交互文本的实际出现次数；不建立逐实例身份或状态，差异需审查布局适配')
    blocked = {g['semantic'] for data in inspected.values() for g in data['ambiguous']}
    union = sorted({s for d in inspected.values() for s in d['anchors']} | blocked)
    for semantic in union:
        actual = {r: d['anchors'].get(semantic) for r, d in inspected.items()}
        observed = next((n for n in actual.values() if n), {})
        title = semantic_label(observed, semantic)
        error = bool(invalid) or semantic in blocked
        present = all(actual.values())
        emit(semantic, 'presence', '存在性「' + title + '」',
             'error' if error else ('passed' if present else 'failed'),
             {r: n is not None for r, n in actual.items()},
             '实际观测差异需审查布局适配；无稳定ID时不推断跨标签对应关系，不能直接认定缺陷')
        for kind, fields, name in [('text', ('text', 'description'), '完整文本'),
                                    ('state', ('enabled', 'visible'), '可用与可见状态')]:
            if kind == 'text' and semantic.startswith('parent:'):
                continue  # The relation provides no text or icon-function evidence.
            values = {r: {f: n.get(f) for f in fields} if n else None for r, n in actual.items()}
            if kind == 'text' and observed.get('comparison_only'):
                values = {r: n['comparison_context'].get('labels', n['comparison_context'].get('hint'))
                          if n else None for r, n in actual.items()}
            unknown = kind == 'state' and any(n and any(type(n.get(f)) is not bool for f in fields)
                                                   for n in actual.values())
            equal = present and len({_digest(v) for v in values.values()}) == 1
            emit(semantic, kind, name + '「' + title + '」',
                 'error' if error or unknown else ('passed' if equal else 'failed'), values,
                 '完整内容比较；忽略位置、尺寸、列数及布局包装类型')
    return checks


_UNSAFE = re.compile(r'delet|remove|clear|save|send|submit|buy|pay|purchase|upload|download|sync|'
                     r'login|sign.?in|logout|allow|consent|accept|agree|permission|privacy|share|'
                     r'connect|subscribe|play|record|add|create|edit|reset|删除|清空|保存|发送|提交|'
                     r'购买|支付|上传|下载|同步|登录|退出|允许|同意|授权|隐私|分享|连接|订阅|播放|录制|新增|创建|编辑|重置', re.I)
_SAFE = re.compile(r'^(settings?|about|help|search|menu|back|设置|关于|帮助|搜索|菜单|返回)$', re.I)


def navigation_candidates(observations: dict, source_hints=None, *, required_roles=ROLES) -> dict:
    """Only unique matched, enabled navigation; source hints are informational."""
    inspected = {r: inspect_ui(e) for r, e in observations.items()}
    actions, skipped = [], []
    union = sorted({s for d in inspected.values() for s in d['anchors']})
    for semantic in union:
        nodes = {r: d['anchors'].get(semantic) for r, d in inspected.items()}
        node = next(n for n in nodes.values() if n)
        if not any(n and n.get('clickable') for n in nodes.values()):
            continue
        label = semantic_label(node, semantic)
        reason = None
        if set(inspected) != set(required_roles) or any(d['errors'] for d in inspected.values()):
            reason = '实际证据不完整'
        elif any(n and n.get('comparison_only') for n in nodes.values()):
            reason = '观测标签、提示或父子关系仅用于比较，未建立可执行的原生选择器'
        elif any(not n or not all(n.get(f) is True for f in ('clickable', 'enabled', 'visible')) for n in nodes.values()):
            reason = '未在所有角色唯一匹配可用控件'
        elif len({(n.get('text', ''), n.get('description', '')) for n in nodes.values()}) != 1:
            reason = '控件标签不一致'
        elif _UNSAFE.search(' '.join(str(node.get(f, '')) for f in ('text', 'description', 'key'))):
            reason = '可能写入、外部访问、隐私或破坏性操作'
        elif not _SAFE.fullmatch(label.strip()) and not re.search(r'tab|navigation|menuitem', node.get('type', ''), re.I):
            reason = '未知操作语义，不自动执行'
        if reason:
            skipped.append({'semantic': semantic, 'label': label, 'reason': reason})
        elif len(actions) >= 6:
            skipped.append({'semantic': semantic, 'label': label, 'reason': '达到导航探索上限'})
        else:
            actions.append({'label': label, 'semantic': semantic, 'kind': 'tap',
                            'by_role': {r: n['selector'] for r, n in nodes.items()}})
    for role, data in inspected.items():
        skipped.extend({'role': role, 'semantic': g['semantic'], 'reason': g['reason']} for g in data['ambiguous'])
        skipped.extend({'role': role, 'reason': g['reason'], 'node': g['node']}
                       for g in data['coverage']['omitted_controls'])
    return {'actions': actions, 'skipped': skipped,
            'coverage': {'strategy': 'bounded conservative observed navigation', 'limit': 6,
                         'source_hints_used_for_execution': False, 'unexplored_actions': len(skipped)}}


def freeze_plan(plan: dict) -> dict:
    frozen = copy.deepcopy(plan)
    frozen.pop('digest', None)
    frozen['digest'] = _digest(frozen)
    validate_plan(frozen)
    return frozen


def validate_plan(plan: dict) -> None:
    if not isinstance(plan, dict) or plan.get('schema') != 1 or not isinstance(plan.get('bundle'), str) or not plan['bundle'].strip():
        raise ValueError('Invalid plan schema or bundle')
    if plan.get('execution_mode','parallel') not in ('parallel','sequential'):
        raise ValueError('Invalid plan execution mode')
    unsigned = {k: v for k, v in plan.items() if k != 'digest'}
    if plan.get('digest') != _digest(unsigned):
        raise ValueError('Plan digest mismatch')
    checkpoints = plan.get('checkpoints')
    if not isinstance(checkpoints, list) or not checkpoints or not isinstance(plan.get('coverage'), dict):
        raise ValueError('Missing checkpoints or coverage')
    ids = set()
    for point in checkpoints:
        if not isinstance(point, dict) or any(not isinstance(point.get(f), str) or not point[f].strip() for f in ('id', 'label')):
            raise ValueError('Invalid checkpoint')
        if point['id'] in ids or not isinstance(point.get('path'), list):
            raise ValueError('Duplicate checkpoint or missing path')
        ids.add(point['id'])
        for action in point['path']:
            if not isinstance(action, dict) or action.get('kind') != 'tap' or not action.get('semantic') or not action.get('label'):
                raise ValueError('Invalid navigation action')
            selectors = action.get('by_role')
            if not isinstance(selectors, dict) or set(selectors) != ROLES:
                raise ValueError('Missing role selectors')
            for selector in selectors.values():
                if not isinstance(selector, dict) or not selector or set(selector) - {'key', 'resource_id', 'type', 'text', 'description'}:
                    raise ValueError('Invalid selector')
                if any(not isinstance(v, str) or not v.strip() for v in selector.values()):
                    raise ValueError('Empty selector')
                if not any(k in selector for k in ('key', 'resource_id', 'text', 'description')):
                    raise ValueError('Selector requires identity')
