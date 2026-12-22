"""Conservative observations, source candidates, and comparable-state diffs."""
from __future__ import annotations

from collections import Counter
import math
from pathlib import Path
import re


def analyze(evidence: dict, source_root: Path | None = None) -> dict:
    if evidence.get('schema') != 1 or not evidence.get('scenario'):
        raise ValueError('Expected schema=1 evidence with a scenario')
    width = evidence['viewport']['width']
    if not all(isinstance(evidence['viewport'].get(k), (int, float)) and math.isfinite(evidence['viewport'][k])
               and evidence['viewport'][k] > 0 for k in ('width', 'height')):
        raise ValueError('Invalid viewport dimensions')
    capabilities = set(evidence.get('capabilities', []))
    unsupported = [kind for kind, capability in [('text-clipping', 'text-metrics'), ('occlusion', 'hit-test')]
                   if capability not in capabilities]
    unsupported += evidence.get('unverified_checks', [])
    issues = []
    for node in evidence['nodes']:
        rect = node.get('rect')
        if rect and (not all(isinstance(rect.get(k), (int, float)) and math.isfinite(rect[k])
                             for k in ('x', 'y', 'width', 'height')) or rect['width'] < 0 or rect['height'] < 0):
            raise ValueError('Invalid node geometry')
        if not rect or not node.get('visible', True) or rect['width'] <= 0 or rect['height'] <= 0:
            continue
        reasons = []
        if 'geometry' in capabilities and (rect['x'] < -1 or rect['x'] + rect['width'] > width + 1):
            reasons.append(('horizontal-overflow', f"Horizontal bounds [{rect['x']:.1f}, {rect['x']+rect['width']:.1f}] exceed width {width}."))
        if 'text-metrics' in capabilities and node.get('text_clipped') is True:
            reasons.append(('text-clipping', 'Text exceeds a clipping box; inspect whether truncation is intentional.'))
        if 'hit-test' in capabilities and node.get('occluded') is True:
            reasons.append(('occlusion', f"Interactive center hit-test is blocked by {node.get('occluder', 'another element')}."))
        for kind, reason in reasons:
            issue = {'id': kind + ':' + node['key'], 'kind': kind, 'node': node['key'], 'text': node.get('text', ''),
                     'rect': rect, 'observation': reason, 'status': 'candidate',
                     'source_candidates': locate(node, source_root) if source_root else []}
            for field in ('computed_style', 'matched_rules', 'metrics', 'occluder_evidence', 'ancestor_evidence'):
                if field in node:
                    issue[field] = node[field]
            issues.append(issue)
    if 'text-ranges' in capabilities:
        grouped = [node for node in evidence['nodes'] if node.get('visible', True) and node.get('text_groups') and node.get('text')]
        for index, first in enumerate(grouped):
            for second in grouped[index+1:]:
                common = set(first['text_groups']) & set(second['text_groups'])
                if not common:
                    continue
                collisions = []
                for a in first.get('text_rects', []):
                    for b in second.get('text_rects', []):
                        if any(not all(isinstance(box.get(k), (int, float)) and math.isfinite(box[k]) for k in ('x','y','width','height')) for box in (a,b)):
                            raise ValueError('Invalid text range geometry')
                        x = min(a['x']+a['width'], b['x']+b['width']) - max(a['x'], b['x'])
                        y = min(a['y']+a['height'], b['y']+b['height']) - max(a['y'], b['y'])
                        if x > 1 and y > 1:
                            collisions.append({'overlap_width':x,'overlap_height':y})
                if collisions:
                    issues.append({'id':'text-overlap:'+first['key']+':'+second['key'], 'kind':'text-overlap',
                                   'node':first['key'], 'peer_node':second['key'], 'text':first['text'],
                                   'rect':first['rect'], 'metrics':collisions[0], 'groups':sorted(common),
                                   'matched_rules':first.get('matched_rules', []), 'computed_style':first.get('computed_style', {}),
                                   'ancestor_evidence':first.get('ancestor_evidence', []),
                                   'observation':'Text range rectangles overlap within a declared required-label group.',
                                   'status':'candidate', 'source_candidates':[]})
    return {'schema': 1, 'scenario': evidence['scenario'], 'producer': evidence['producer'],
            'viewport': evidence['viewport'], 'issues': issues, 'unsupported': unsupported,
            'warnings': evidence.get('warnings', []), 'page_errors': evidence.get('page_errors', []),
            'verdict': 'candidates-found' if issues else ('incomplete' if unsupported else 'no-observed-defects')}


def locate(node: dict, root: Path) -> list[dict]:
    root = root.resolve()
    candidates: list[dict] = []
    hint = node.get('source_hint')
    if isinstance(hint, str):
        match = re.search(r'(.+\.(?:ets|ts|html|css|js)):(\d+)(?::\d+)?$', hint)
        if match:
            path = (root / match[1]).resolve()
            if path.is_relative_to(root) and path.is_file():
                candidates.append({'path': path.relative_to(root).as_posix(), 'line': int(match[2]), 'basis': 'debugLine'})
    # ponytail: bounded literal scan; use AST/source maps when ambiguity becomes a measured problem.
    key = node.get('dom_id') or (node['key'] if node.get('match') == 'id' else '')
    terms = ([f'id="{key}"', f"id='{key}'", f'#{key}'] if key else [])
    terms += ['.' + name for name in node.get('classes', []) if re.fullmatch(r'[\w-]+', name)]
    text = str(node.get('text', '')).strip()
    if 3 <= len(text) <= 100:
        terms.append(text)
    if not terms:
        return candidates
    count = 0
    for path in sorted(root.rglob('*')):
        if any(part in ('node_modules', '.git', 'target', 'build', '.runtime', '.haprepair-backups') for part in path.relative_to(root).parts):
            continue
        if path.suffix not in ('.html', '.css', '.js', '.ts', '.ets') or not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        if not path.resolve().is_relative_to(root):
            continue
        count += 1
        if count > 500:
            break
        for number, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
            if any(term in line for term in terms):
                candidates.append({'path': path.relative_to(root).as_posix(), 'line': number,
                                   'basis': 'literal-match (candidate, not proven cause)', 'excerpt': line.strip()[:240]})
                if len(candidates) >= 12:
                    return candidates
    return candidates


def compare(before: dict, after: dict) -> dict:
    if before['scenario'] != after['scenario']:
        raise ValueError('Cannot compare different scenarios')
    # A scenario name alone cannot verify equivalent app state; replay/setup remains caller responsibility.
    old, new = analyze(before), analyze(after)
    old_ids = {x['id'] for x in old['issues']}
    new_ids = {x['id'] for x in new['issues']}
    common_capabilities = set(before['capabilities']) & set(after['capabilities'])
    kind_cap = {'horizontal-overflow': 'geometry', 'text-clipping': 'text-metrics', 'occlusion': 'hit-test',
                'text-overlap':'text-ranges'}
    after_nodes = {n['key']: n for n in after['nodes'] if n.get('visible', True) and n.get('rect')
                   and n['rect']['width'] > 0 and n['rect']['height'] > 0}
    resolved, unverifiable = [], []
    for issue in old['issues']:
        if issue['id'] in new_ids:
            continue
        node = after_nodes.get(issue['node'])
        observed = node is not None and (issue['kind'] != 'occlusion' or node.get('occlusion_observed') is True)
        if issue['kind'] == 'text-overlap':
            observed = observed and bool(node.get('text_rects')) and bool(after_nodes.get(issue['peer_node'], {}).get('text_rects'))
        if kind_cap[issue['kind']] not in common_capabilities or not observed:
            unverifiable.append(issue['id'])
        else:
            resolved.append(issue['id'])
    counts_before = Counter(n['key'] for n in before['nodes'])
    counts_after = Counter(n['key'] for n in after['nodes'])
    texts_before = {n['key']: n.get('text', '') for n in before['nodes'] if n.get('match') == 'id'}
    texts_after = {n['key']: n.get('text', '') for n in after['nodes'] if n.get('match') == 'id'}
    text_changes = [{'node': k, 'before': v, 'after': texts_after[k]} for k, v in texts_before.items()
                    if k in texts_after and counts_before[k] == counts_after[k] == 1 and v != texts_after[k]]
    removed = sorted(set(texts_before) - set(texts_after))
    return {'schema': 1, 'scenario': before['scenario'], 'before_count': len(old_ids), 'after_count': len(new_ids),
            'resolved': sorted(resolved), 'new': sorted(new_ids - old_ids), 'persistent': sorted(old_ids & new_ids),
            'unverifiable': sorted(unverifiable), 'text_changes': text_changes, 'removed_id_nodes': removed,
            'same_viewport': before['viewport'] == after['viewport'],
            'unsupported': sorted(set(old['unsupported']) | set(new['unsupported'])),
            'note': 'Candidate comparison only; responsive geometry changes are not automatically defects. Verify scenario state and ID mapping.'}
