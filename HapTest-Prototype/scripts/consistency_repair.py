"""Export report to a model, import bounded edits, verify an unchanged retest.

The default workflow is attended Codex collaboration. This script makes no model
API request; an imported response is never evidence of unattended automation.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haprepair.consistency import summarize
from haprepair.evidence import timestamp, write_json
from haprepair.pipeline import copy_source, tree_hashes
from haprepair.repair import apply_patchset, build_prompt, digest, make_patch
from scripts.consistency_flatnotes import IGNORED, TASKS, verify_test_files

PROFILES = ('phone', 'tablet', 'desktop')
EDITABLE = 'client/views/Note.vue'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def comparable_retest(before, after, tasks=TASKS):
    observed = summarize(after.get('runs', []), PROFILES, tasks)
    guards = {
        'same_test_hashes': bool(before.get('test_hashes')) and before['test_hashes'] == after.get('test_hashes'),
        'tests_unchanged_during_runs': before.get('tests_unchanged') is True and after.get('tests_unchanged') is True,
        'source_unchanged_during_runs': before.get('source_unchanged') is True and after.get('source_unchanged') is True,
        'all_declared_checks_pass': observed['verdict'] == 'passed' and after.get('verdict') == 'passed',
    }
    return {'accepted': all(guards.values()), 'guards': guards, 'observed': observed['counts']}


def output_path(path):
    path = Path(path).resolve()
    if not path.is_relative_to(ROOT / 'out'):
        raise ValueError('Repair output must stay in project out')
    return path


def candidate_matches_retest(source, after, patch):
    current = tree_hashes(source, IGNORED)
    return {
        'current_source_is_retested_version': bool(current) and current == after.get('started_source_hashes'),
        'current_patch_bytes_match': all(current.get(f['path']) == f['after_sha256'] for f in patch['files']),
        'current_frontend_is_retested_build': bool(after.get('frontend_assets'))
            and tree_hashes(source / 'client/dist') == after['frontend_assets'],
    }


def prepare(baseline, output):
    before = read(baseline)
    if before['verdict'] != 'failed' or not verify_test_files(ROOT, before['test_hashes']):
        raise ValueError('Need an observed failure and unchanged baseline tests')
    source = Path(before['source'])
    if tree_hashes(source, IGNORED) != before['started_source_hashes']:
        raise ValueError('Baseline source changed after observation')
    output.mkdir(parents=True, exist_ok=False)
    copy_source(source, output / 'source')
    failures = {run['profile']: {'analysis': {'checks': [c for c in run['checks'] if c.get('passed') is False]}}
                for run in before['runs']}
    report = {'targets': failures, 'requirements': {
        'contract': 'Discard unsaved edits: retain saved UI/API/file content and emit no uncaught application error.',
        'healthy_controls': {row['id']: row['classification'] for row in before['rows']},
        'scope': before['scope'], 'test_hashes': before['test_hashes']}}
    prompt = build_prompt(source, [EDITABLE], report, 'source-and-evidence', match_policy='crlf-lf')
    prompt.update(baseline_report=str(Path(baseline).resolve()), baseline_report_sha256=digest(Path(baseline).read_bytes()),
                  created_at=timestamp(), collaboration='attended Codex; no standalone model API request', max_attempts=2)
    write_json(output / 'model-handoff.json', prompt)
    write_json(output / 'baseline.json', before)
    return {'handoff': str(output / 'model-handoff.json'), 'candidate': str(output / 'source')}


def apply(output, response_path):
    if (output / 'patch.json').exists():
        raise ValueError('Attempt already applied; keep it and prepare a fresh attempt')
    prompt, response = read(output / 'model-handoff.json'), read(response_path)
    edits = response.get('edits')
    if not isinstance(edits, list) or not edits or any(e.get('path') != EDITABLE for e in edits):
        raise ValueError('Only bounded edits to the supplied Note.vue are allowed')
    source = output / 'source'
    if any(digest((source / name).read_bytes()) != value for name, value in prompt['source_hashes'].items()):
        raise ValueError('Candidate source differs from supplied model source')
    patch = make_patch(source, edits, 'attended-codex-report-response', match_policy='crlf-lf')
    write_json(output / 'model-response.json', response)
    write_json(output / 'patch.json', patch)
    (output / 'patch.diff').write_text(patch['diff'], encoding='utf-8')
    apply_patchset(source, patch)
    return {'candidate': str(source), 'patch': str(output / 'patch.diff')}


def accept(output, retest):
    before, after = read(output / 'baseline.json'), read(retest)
    patch = read(output / 'patch.json')
    source = output / 'source'
    original = before['started_source_hashes']
    current = tree_hashes(source, IGNORED | {'.haprepair-backups'})
    changed = {name for name in set(original) | set(current) if original.get(name) != current.get(name)}
    result = comparable_retest(before, after)
    result['guards'].update(candidate_matches_retest(source, after, patch))
    result['guards'].update({
        'original_source_preserved': tree_hashes(Path(before['source']), IGNORED) == original,
        'only_declared_app_file_changed': changed == {EDITABLE},
        'patch_hash_matches_retested_source': Path(after.get('source', '')).resolve() == source.resolve()
            and all(after.get('started_source_hashes', {}).get(f['path']) == f['after_sha256'] for f in patch['files']),
        'retest_files_still_frozen': verify_test_files(ROOT, before['test_hashes']),
        'handoff_report_preserved': digest(Path(read(output / 'model-handoff.json')['baseline_report']).read_bytes())
            == read(output / 'model-handoff.json')['baseline_report_sha256']})
    result.update(accepted=all(result['guards'].values()), completed_at=timestamp(),
                  baseline_verdict=before['verdict'], retest_verdict=after['verdict'],
                  baseline_counts=before['counts'], retest_counts=after['counts'],
                  baseline_report=read(output / 'model-handoff.json')['baseline_report'], retest_report=str(Path(retest).resolve()),
                  model_origin='current Codex attended collaboration; exact runtime model identifier unavailable',
                  model_service_requests=0, attempts=1,
                  scope='One app, three Chrome viewport profiles; no universal or real-device correctness claim.')
    write_json(output / 'closure.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'apply', 'accept'])
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--response', type=Path)
    parser.add_argument('--retest', type=Path)
    args = parser.parse_args()
    output = output_path(args.out)
    if args.action == 'prepare':
        result = prepare(args.baseline, output)
    elif args.action == 'apply':
        result = apply(output, args.response)
    else:
        result = accept(output, args.retest)
    print(json.dumps(result, ensure_ascii=False))
    if result.get('accepted') is False:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
