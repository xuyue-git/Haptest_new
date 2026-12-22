"""Explicit business-control correspondence, never guessed from pixel similarity."""
from .analysis import analyze
from .devices import select_node


def compare_platforms(left: dict, right: dict, mapping: list[dict]) -> dict:
    if left['scenario'] != right['scenario'] or not left.get('state_token') or left.get('state_token') != right.get('state_token'):
        raise ValueError('Cross-platform comparison needs the same scenario and nonempty state token')
    if not mapping or len({m['id'] for m in mapping}) != len(mapping):
        raise ValueError('Nonempty unique business-control mapping required')
    reports = [analyze(left), analyze(right)]
    differences = []
    matched = []
    for control in mapping:
        try:
            a = select_node(left, control['left'])
            b = select_node(right, control['right'])
        except ValueError as error:
            differences.append({'control': control['id'], 'kind': 'missing-or-ambiguous', 'detail': str(error)})
            continue
        matched.append(control['id'])
        for field, kind in [('text', 'text-mismatch'), ('visible', 'visibility-mismatch'), ('enabled', 'enabled-mismatch')]:
            if field in a and field in b and a[field] != b[field]:
                differences.append({'control': control['id'], 'kind': kind, 'left': a[field], 'right': b[field]})
    unsupported = sorted(set(reports[0]['unsupported']) | set(reports[1]['unsupported']))
    checks_ok = all(ev.get('checks') and all(c.get('passed') is True for c in ev['checks']) for ev in (left, right))
    errors = any(ev.get('page_errors') for ev in (left, right))
    candidates = [dict(issue, side=side) for side, report in zip(('left', 'right'), reports) for issue in report['issues']]
    verdict = 'differences-found' if differences or candidates or errors else ('incomplete' if unsupported or not checks_ok else 'no-observed-differences')
    return {'schema': 1, 'scenario': left['scenario'], 'state_token': left['state_token'], 'matched_controls': matched,
            'differences': differences, 'candidates': candidates, 'unsupported': unsupported,
            'functional_checks_passed': bool(checks_ok), 'verdict': verdict,
            'note': 'State token declares a controlled fixture; it does not independently prove equivalent state. Native missing DOM metrics remain unsupported.'}
