"""Pure application-window scope with narrowly recognized ArkUI decorations."""
from collections import Counter
from .consistency_discovery import semantic_identity, semantic_label


def preparation_blocker(raw: dict) -> str | None:
    focused = [window for window in raw.get('children', []) if window.get('attributes', {}).get('focused') == 'true']
    if len(focused) != 1 or focused[0].get('attributes', {}).get('bundleName') != 'com.huawei.hmos.inputmethod':
        return None
    rows = []
    def visit(node):
        attributes = node.get('attributes', {})
        if attributes.get('visible') not in (True, 'true'):
            return
        rows.append(attributes)
        for child in node.get('children', []):
            visit(child)
    visit(focused[0])
    buttons = {(a.get('id'), a.get('text')) for a in rows
               if a.get('type') == 'Button' and a.get('clickable') in (True, 'true')}
    if ({('Paf.Permission.button_cancel', '取消'), ('Paf.Permission.button_confirm', '同意')} <= buttons
            and any(a.get('text') == '小艺输入法' for a in rows)
            and any(isinstance(a.get('text'), str) and '本应用需要联网' in a['text'] and '隐私' in a['text'] for a in rows)):
        return '小艺输入法首次联网与隐私提示占据前台；请手动完成输入法初始化后重测。原图和原生层级已保存。'
    return None


def platform_chrome(raw: dict, bundle: str) -> list[dict]:
    exclusions = []
    buttons = {'EnhanceMaximizeBtn', 'EnhanceMinimizeBtn', 'EnhanceCloseBtn'}
    def attributes(node):
        return node.get('attributes', {})
    def default_title(node):
        leaves = []
        def visit(current):
            a = attributes(current)
            children = current.get('children', [])
            if not children:
                leaves.append((a.get('type'), a.get('id')))
                return a.get('clickable') == 'false'
            return (a.get('type') in ('DecorBar', 'Row') and not a.get('text') and not a.get('description')
                    and a.get('clickable') == 'false' and all(visit(child) for child in children))
        return visit(node) and Counter(leaves) == Counter([('Image', 'enhanceAppIcon'), ('Text', 'enhanceAppLabel')])
    def default_buttons(node):
        children = node.get('children', [])
        if len(children) != 3 or {attributes(c).get('id') for c in children} != buttons:
            return False
        return (not attributes(node).get('text') and not attributes(node).get('description')
                and attributes(node).get('clickable') == 'false'
                and all(attributes(c).get('type') == 'Button' and not attributes(c).get('text')
                   and not attributes(c).get('description') and len(c.get('children', [])) == 1
                   and attributes(c['children'][0]).get('type') == 'Image'
                   and attributes(c['children'][0]).get('clickable') == 'false'
                   and not attributes(c['children'][0]).get('text')
                   and not attributes(c['children'][0]).get('description')
                   and not c['children'][0].get('children') for c in children))
    for window_index, window in enumerate(raw.get('children', [])):
        if attributes(window).get('bundleName') != bundle:
            continue
        for modal_index, modal in enumerate(window.get('children', [])):
            if attributes(modal).get('type') != 'ContainerModal':
                continue
            columns = [(i, c) for i, c in enumerate(modal.get('children', [])) if attributes(c).get('type') == 'Column']
            if len(columns) != 1:
                continue
            column_index, column = columns[0]
            stacks = [(i, c) for i, c in enumerate(column.get('children', [])) if attributes(c).get('type') == 'Stack']
            if len(stacks) != 1 or attributes(stacks[0][1]).get('id') != 'ContainerModalStack':
                continue
            prefix = f'root/{window_index}/{modal_index}'
            def title(node, path):
                a = attributes(node)
                if a.get('type') == 'DecorBar' and a.get('id') == 'ContainerModalTitleRow' and default_title(node):
                    exclusions.append(dict(path=path, rule='arkui-container-modal-v1', kind='default-window-title'))
            def controls(node, path):
                a = attributes(node)
                if a.get('type') != 'Row':
                    return
                if a.get('id') == 'containerModalButtonRowId' and default_buttons(node):
                    exclusions.append(dict(path=path, rule='arkui-container-modal-v1', kind='default-window-controls'))
                elif (not a.get('id') and not a.get('text') and not a.get('description')
                      and a.get('clickable') == 'false' and len(node.get('children', [])) == 1):
                    controls(node['children'][0], path + '/0')
            for i, child in enumerate(column.get('children', [])):
                title(child, f'{prefix}/{column_index}/{i}')
            for i, child in enumerate(modal.get('children', [])):
                if i != column_index:
                    title(child, f'{prefix}/{i}')
                    controls(child, f'{prefix}/{i}')
    return exclusions


def scope_application(raw: dict, evidence: dict, bundle: str) -> dict:
    attributes_by_path, raw_by_path = {}, {}
    def raw_paths(node, path='root'):
        attributes_by_path[path] = node.get('attributes', {})
        raw_by_path[path] = node
        for index, child in enumerate(node.get('children', [])):
            raw_paths(child, path + '/' + str(index))
    raw_paths(raw)
    windows = [(i, row.get('attributes', {})) for i, row in enumerate(raw.get('children', []))
               if row.get('attributes', {}).get('bundleName') == bundle]
    prefixes = [f'root/{i}' for i, _ in windows]
    exclusions = platform_chrome(raw, bundle)
    nodes = [dict(node) for node in evidence.get('nodes', [])
             if any(node.get('path') == p or node.get('path', '').startswith(p + '/') for p in prefixes)
             and not any(node.get('path') == e['path'] or node.get('path', '').startswith(e['path'] + '/') for e in exclusions)]
    bases = Counter(n.get('key', '').split('@root/')[0] for n in nodes if n.get('match') == 'ambiguous-id')
    renamed = {}
    for node in nodes:
        attributes = attributes_by_path.get(node.get('path'), {})
        for field in ('enabled', 'visible'):
            value = attributes.get(field)
            node[field] = value if type(value) is bool else True if value == 'true' else False if value == 'false' else None
        base = node.get('key', '').split('@root/')[0]
        if node.get('match') == 'ambiguous-id' and bases[base] == 1:
            renamed[node['key']] = base
            node.update(key=base, match='id')
    for node in nodes:
        if node.get('parent') in renamed:
            node['parent'] = renamed[node['parent']]
    _comparison_contexts(nodes, raw_by_path)
    return dict(evidence, nodes=nodes, platform_chrome_exclusions=exclusions,
                window_focused=any(a.get('focused') == 'true' for _, a in windows),
                window_scope='actual native windows for ' + bundle + '; recognized default ArkUI decorations excluded')


def _comparison_contexts(nodes: list[dict], raw_by_path: dict) -> None:
    """Attach observed label multisets/hints, never IDs or executable selectors."""
    by_path = {n['path']: n for n in nodes}
    eligible = []
    for node in nodes:
        # Recompute from raw even when the caller supplies a previously scoped packet.
        node.pop('comparison_context', None)
        if (node.get('match') != 'structural-path' or node.get('clickable') is not True
                or not node.get('type') or node.get('text') or node.get('description')):
            continue
        path, ancestors_visible = node['path'], True
        while path != 'root':
            visible = raw_by_path[path].get('attributes', {}).get('visible')
            if visible is not True and visible != 'true':
                ancestors_visible = False
                break
            path = path.rsplit('/', 1)[0]
        if not ancestors_visible:
            continue
        eligible.append(node)
        hint = raw_by_path[node['path']].get('attributes', {}).get('hint')
        if isinstance(hint, str) and hint.strip():
            node['comparison_context'] = dict(rule='visible-native-hint-v1', hint=hint,
                                              source_paths=[node['path']])
            continue
        labels, excluded = [], []
        def visit(current, path):
            observed = by_path.get(path)
            if observed is None:
                return False
            attributes = current.get('attributes', {})
            if observed.get('visible') is False:
                return True
            if observed.get('visible') is not True:
                return False
            clickable = attributes.get('clickable')
            if clickable is True or clickable == 'true':
                excluded.append(path)
                return True
            if clickable is not False and clickable != 'false':
                return False
            content = {field: observed.get(field, '') for field in ('text', 'description')}
            if any(not isinstance(value, str) for value in content.values()):
                return False
            if any(content.values()):
                labels.append((content, path))
            return all(visit(child, path + '/' + str(i)) for i, child in enumerate(current.get('children', [])))
        path = node['path']
        complete = all(visit(child, path + '/' + str(i))
                       for i, child in enumerate(raw_by_path[path].get('children', [])))
        if complete and labels:
            labels.sort(key=lambda row: (row[0]['text'], row[0]['description'], row[1]))
            node['comparison_context'] = dict(rule='visible-descendant-labels-v1',
                labels=[content for content, _ in labels], source_paths=[p for _, p in labels],
                excluded_interactive_paths=excluded)
    # ponytail: one direct interaction only; no recursive relative identities or positional pairing.
    meaningful = [n for n in nodes if n.get('text') or n.get('description') or n.get('clickable')]
    identities = Counter(semantic_identity(n) for n in meaningful)
    keys = Counter(n.get('key') for n in meaningful if n.get('key'))
    for node in eligible:
        if 'comparison_context' in node:
            continue
        parent_path = node['path'].rsplit('/', 1)[0]
        parent = by_path.get(parent_path)
        if not parent:
            continue
        identity = semantic_identity(parent)
        if (identities[identity] != 1 or keys[parent.get('key')] != 1 or parent.get('match') == 'ambiguous-id'
                or (parent.get('clickable') is not True and not identity.startswith('id:'))
                or (not identity.startswith('id:') and not parent.get('text') and not parent.get('description')
                    and 'comparison_context' not in parent)):
            continue
        children = raw_by_path[parent_path].get('children', [])
        if any(not isinstance(c.get('attributes', {}).get('type'), str) or not c['attributes']['type']
               or type(c['attributes'].get('clickable')) is not bool and c['attributes'].get('clickable') not in ('true','false')
               for c in children):
            continue
        interactive = [i for i, child in enumerate(children)
                       if child['attributes'].get('clickable') in (True, 'true')]
        if len(interactive) != 1 or parent_path + '/' + str(interactive[0]) != node['path']:
            continue
        node['comparison_context'] = dict(rule='unique-parent-control-v1', parent_semantic=identity,
            parent_label=semantic_label(dict(parent, comparison_only='comparison_context' in parent), identity),
            parent_source_path=parent_path, source_paths=[node['path']])
