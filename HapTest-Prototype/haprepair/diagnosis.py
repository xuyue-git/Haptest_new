"""Small, auditable observation-to-source cards; candidates are not causal proof."""
from __future__ import annotations

from pathlib import Path
import re

from .repair import comparison_text, digest, source_path


PROPERTIES = {
    'horizontal-overflow': ('width', 'min-width', 'max-width', 'padding', 'margin'),
    'text-clipping': ('width', 'white-space', 'overflow', 'overflow-wrap', 'word-break'),
    'occlusion': ('position', 'bottom', 'top', 'left', 'right', 'height', 'z-index'),
    'text-overlap': ('width', 'min-width', 'max-width', 'padding', 'margin', 'white-space', 'overflow-wrap', 'word-break', 'font-size', 'display', 'grid-template-columns'),
}


def _declarations(text: str) -> dict[str, str]:
    return {name.strip(): value.strip().removesuffix('!important').strip()
            for chunk in text.split(';') if ':' in chunk
            for name, value in [chunk.split(':', 1)]}


def _source_candidate(root: Path, rule: dict, role: str, kind: str, computed: dict) -> dict | None:
    path_name, selector = rule.get('stylesheet'), rule.get('selector')
    if not isinstance(path_name, str) or not isinstance(selector, str) or selector == 'element.style':
        return None
    if '/' not in path_name and '\\' not in path_name:
        matches = [p for p in root.rglob(path_name)
                   if p.is_file() and p.resolve().is_relative_to(root.resolve())
                   and not any(part in ('node_modules','.git','build','target','out','.tools','.haprepair-backups',
                                        '.hvigor','.gradle','oh_modules') for part in p.relative_to(root).parts)]
        if len(matches) != 1:
            return None
        path = matches[0].resolve()
    else:
        path = (root/path_name).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file() or path.stat().st_size > 2_000_000:
        return None
    relevant = PROPERTIES[kind]
    observed = _declarations(rule.get('declarations', ''))
    if not any(any(prop == wanted or prop.startswith(wanted+'-') for wanted in relevant) for prop in observed):
        return None
    raw_source = path.read_bytes().decode('utf-8', errors='replace')
    source = re.sub(r'/\*.*?\*/',lambda match:re.sub(r'[^\r\n]',' ',match.group()),raw_source,flags=re.S)
    matches = []
    for match in re.finditer(r'(?<![\w.#-])'+re.escape(selector)+r'\s*\{([^{}]*)\}', source):
        values = _declarations(match.group(1))
        exact = sum(values.get(k) == v for k, v in observed.items() if k in values)
        if exact:
            matches.append((exact, match))
    if not matches:
        return None
    _, match = max(matches, key=lambda pair: pair[0])
    source_values = _declarations(match.group(1))
    source_rule=raw_source[match.start():match.end()]
    # A matching active rule is stronger than a text hit, but cascade and causality remain unproven.
    return {'path':path.relative_to(root.resolve()).as_posix(),
            'line':source.count('\n', 0, match.start())+1, 'selector':selector,
            'source_rule':source_rule if len(source_rule) <= 1200 else None,
            'declarations':{k:v for k,v in source_values.items()
                            if any(k == p or k.startswith(p+'-') for p in relevant)},
            'conditions':rule.get('conditions', []), 'role':role,
            'computed_agreement':[prop for prop,value in observed.items() if computed.get(prop) == value
                                  and any(prop == wanted or prop.startswith(wanted+'-') for wanted in relevant)],
            'basis':'active CSSOM selector plus matching source declaration',
            'causality':'hypothesis'}


def _source_candidates(issue: dict, root: Path) -> list[dict]:
    rules = []
    if issue['kind'] in ('horizontal-overflow', 'text-overlap'):
        ancestors = issue.get('ancestor_evidence', [])[:5]
        for depth, ancestor in reversed(list(enumerate(ancestors, 1))):
            rules += [(f'ancestor-{depth}', rule,ancestor.get('computed_style',{})) for rule in ancestor.get('matched_rules', [])]
    rules += [('observed-element', rule,issue.get('computed_style',{})) for rule in issue.get('matched_rules', [])]
    blocker = issue.get('occluder_evidence') or {}
    rules += [('hit-test-blocker', rule,blocker.get('computed_style',{})) for rule in blocker.get('matched_rules', [])]
    found = []
    for role, rule, computed in reversed(rules):
        candidate = _source_candidate(root, rule, role, issue['kind'],computed)
        if candidate and not any((x['path'],x['line'],x['selector']) ==
                                 (candidate['path'],candidate['line'],candidate['selector']) for x in found):
            found.append(candidate)
    if issue['kind'] == 'horizontal-overflow':
        # Numeric min-width agreement is evidence of an active constraint, not causal proof.
        found.sort(key=lambda item:('min-width' in item['computed_agreement'],
                                    'width' in item['computed_agreement']),reverse=True)
    return found[:5]


def _views(report: dict) -> list[dict]:
    if isinstance(report.get('viewports'), list):
        return report['viewports']
    if report.get('viewport'):
        return [report]
    return [dict(item['analysis'], target_id=name) for name,item in report.get('targets', {}).items() if 'analysis' in item]


def _runtime_candidate(root: Path, trace: dict) -> dict | None:
    """Executed code is a candidate only when its exact source identity still agrees."""
    try:
        path = source_path(root, trace['path'])
        raw = path.read_bytes()
        text = raw.decode('utf-8')
        fragment = trace['source_fragment']
        if (trace.get('count', 0) <= 0 or digest(raw) != trace.get('source_sha256')
                or not isinstance(fragment, str) or not fragment or len(fragment) > 6000
                or text.count(fragment) != 1):
            return None
        line = text.count('\n', 0, text.index(fragment)) + 1
        if line != trace.get('line'):
            return None
        return {'path':trace['path'], 'line':line, 'source_rule':fragment,
                'function':trace.get('function'), 'execution_count':trace['count'],
                'role':'executed-during-check', 'basis':trace.get('basis'),
                'causality':'hypothesis'}
    except (KeyError, ValueError, OSError, TypeError):
        return None


def _functional_findings(report: dict, root: Path) -> list[dict]:
    findings = []
    for target_id, target in report.get('targets', {}).items():
        for check in target.get('checks', []):
            if check.get('action') != 'assert_business' or check.get('passed') is not False:
                continue
            if check.get('diagnostic_kind') and any(issue.get('kind') == check['diagnostic_kind']
                                                   for issue in target.get('analysis', {}).get('issues', [])):
                continue
            candidates = []
            for trace in check.get('runtime_trace', []):
                candidate = _runtime_candidate(root, trace)
                if candidate and not any((c['path'], c['line']) == (candidate['path'], candidate['line']) for c in candidates):
                    candidates.append(candidate)
            node = check['id']
            findings.append({'id':f'{target_id}:functional-failure:{node}',
                             'kind':'functional-failure', 'observed_node':node,
                             'observation':check['requirement'],
                             'boundary':{'target_id':target_id, 'actual':check.get('actual'),
                                         'expected':check.get('expected')},
                             'source_candidates':candidates,
                             'inference':'These functions executed during this check. Execution and source agreement do not prove the faulty branch or causal role.'})
    return findings


def diagnose(report: dict, root: Path) -> dict:
    findings = _functional_findings(report, root)
    for view_index, view in enumerate(_views(report)):
        viewport = view['viewport']
        issues = view.get('issues', [])
        by_kind = {kind:[item for item in issues if item.get('kind') == kind] for kind in PROPERTIES}
        for kind, group in by_kind.items():
            if not group:
                continue
            ranked = sorted(group, key=lambda issue: (
                bool(_source_candidates(issue,root)),
                any(rule.get('conditions') for rule in issue.get('matched_rules', [])),
                issue.get('rect',{}).get('width',0)), reverse=True)
            chosen = ranked[0]
            rect = chosen.get('rect', {})
            boundary = {'viewport':viewport, 'element_rect':rect,
                        'producer':view.get('producer'), 'target_id':view.get('target_id')}
            if kind == 'horizontal-overflow':
                boundary['right_exceeds_viewport_by'] = round(rect.get('x',0)+rect.get('width',0)-viewport['width'],2)
                boundary['ancestor_chain'] = [
                    {'selector': ancestor.get('selector'), 'rect': ancestor.get('rect'),
                     'computed_width': (ancestor.get('computed_style') or {}).get('width'),
                     'computed_min_width': (ancestor.get('computed_style') or {}).get('min-width')}
                    for ancestor in chosen.get('ancestor_evidence', [])[:5]]
            elif kind == 'text-clipping':
                metrics = chosen.get('metrics', {})
                boundary['measured_text_box'] = {k:metrics.get(k) for k in
                    ('scrollWidth','clientWidth','scrollHeight','clientHeight','overflowX','overflowY')}
                boundary['intentional_truncation_unknown'] = True
            elif kind == 'text-overlap':
                boundary.update(chosen.get('metrics', {}))
                boundary['peer_node'] = chosen.get('peer_node')
                boundary['required_label_groups'] = chosen.get('groups', [])
            else:
                boundary['occluder'] = (chosen.get('occluder_evidence') or {}).get('selector') or chosen.get('occluder')
                boundary['native_overlay_unknown'] = (view.get('producer') not in ('harmony-webview-cdp','android-webview-cdp')
                                                        or 'native-overlay-occlusion' in view.get('unsupported',[]))
            findings.append({'id':f'{view.get("target_id",view_index)}:{kind}:{chosen["node"]}',
                             'kind':kind,'observed_node':chosen['node'],
                             'observation':chosen.get('observation',kind),
                             'boundary':boundary,
                             'other_observed_nodes':[item['node'] for item in group if item is not chosen][:15],
                             'other_observations':[{'node':item['node'],'rect':item.get('rect'),
                                                    'source_candidates':_source_candidates(item,root)[:1],
                                                    'same_cause':'unverified'}
                                                   for item in group if item is not chosen][:15],
                             'source_candidates':_source_candidates(chosen,root),
                             'inference':'These rules match the observed element, its ancestors or its hit-test blocker. Their causal role remains unverified; test each observation after the edit.'})
    native_unknown = ['native-overlay-occlusion','native-webview-orientation']
    views = _views(report)
    if views and all(view.get('producer') == 'harmony-webview-cdp' for view in views):
        native_unknown = sorted({check for view in views for check in view.get('unsupported',[])})
    return {'schema':1,'scenario':report.get('scenario'),'scope':'observed UI and supplied source only',
            'findings':findings,'unverified':native_unknown,
            'checklist':['Confirm which viewport and UI state reproduce each observation.',
                         'Check the element and, for occlusion, the hit-test blocker; inspect active media rules and cascade.',
                         'Calculate outer width using box-sizing, padding, borders and margins before choosing a width or min-width.',
                         'Distinguish direct fault from child symptoms; do not remove or hide required content.',
                         'Use exact unique source fragments. Apply in an isolated copy only.',
                         'Rebuild or reload and recapture every target viewport; require zero residual/new issues and passing functional checks.'],
            'warning':'Candidate source lines and hypothesized causes are not verified until counterfactual patch and regression.'}


def validate_inspection(answer: dict, card: dict, *, match_policy: str = 'exact') -> None:
    """Reject invented citations; this checks grounding, not correctness of reasoning."""
    comparison_text('', match_policy)
    findings = card.get('findings', [])
    items = answer.get('inspection')
    if not isinstance(items, list) or len(items) != len(findings):
        raise ValueError('One structured inspection is required for each finding')
    expected = {f['id']:f for f in findings}
    if len(expected) != len(findings):
        raise ValueError('Duplicate finding identifiers')
    seen = set()
    candidate_paths = set()
    cited_rules = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Inspection entries must be objects')
        key = item.get('id')
        if key not in expected or key in seen:
            raise ValueError('Inspection identifies an unknown or duplicate observed node')
        seen.add(key)
        finding = expected[key]
        observed=finding['observed_node']
        same_node=(item.get('node') == observed or
                   (re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*',observed) and item.get('node') == '#'+observed))
        if item.get('kind') != finding['kind'] or not same_node:
            raise ValueError('Inspection kind/node does not match finding identity')
        candidates = finding['source_candidates']
        if candidates:
            cited=next((c for c in candidates if (item.get('path'),item.get('line')) == (c['path'],c['line'])),None)
            if cited is None:
                raise ValueError('Inspection source line is not grounded in the supplied candidates')
            candidate_paths.update(c['path'] for c in candidates)
            if cited.get('source_rule'):
                cited_rules.setdefault(cited['path'],[]).append(cited['source_rule'])
        elif item.get('path') or item.get('line') not in (None,0):
            raise ValueError('An ungrounded finding cannot cite a source line')
        if not all(isinstance(item.get(field),str) and item[field].strip() for field in
                   ('hypothesis','alternative','regression_check')):
            raise ValueError('Inspection needs hypothesis, alternative and regression check')
    if answer.get('edits') and (not candidate_paths or any(edit.get('path') not in candidate_paths for edit in answer['edits'])):
        raise ValueError('Proposed edits must stay within grounded candidate files')
    for edit in answer.get('edits',[]):
        rules=cited_rules.get(edit.get('path'),[])
        old=edit.get('old')
        if rules and (not isinstance(old,str) or not any(comparison_text(rule, match_policy) in
                                                       comparison_text(old, match_policy) for rule in rules)):
            raise ValueError('Proposed edit must include a cited source rule in its exact old text')
