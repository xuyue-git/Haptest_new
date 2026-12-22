"""Report/attended response/isolated build/unchanged native retest acceptance."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haprepair.devices import run_command
from haprepair.evidence import timestamp, write_json
from haprepair.pipeline import IGNORED_SOURCE_NAMES, copy_source, tree_hashes
from haprepair.repair import apply_patchset, build_prompt, digest, make_patch

TASKS = ('N01-create-save-reopen', 'N02-edit-restart', 'N03-explicit-search',
         'N04-search-return-freshness', 'N05-delete-cancel', 'N06-delete-confirm',
         'N07-trash-create-ownership', 'N08-healthy-survival')
EDITABLE = ('entry/src/main/ets/pages/NoteSearch.ets', 'entry/src/main/ets/pages/Index.ets')


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8-sig'))


def expected_candidate(before: dict, patch: dict) -> dict | None:
    expected = dict(before.get('source_hashes', {}))
    files = patch.get('files', [])
    if not expected or not files or len({f.get('path') for f in files}) != len(files):
        return None
    for file in files:
        name = file.get('path')
        if name not in EDITABLE or expected.get(name) != file.get('before_sha256') or not file.get('after_sha256'):
            return None
        expected[name] = file['after_sha256']
    return expected


def valid_observation(check: dict) -> bool:
    expected, actual = check.get('expected'), check.get('actual')
    if not isinstance(expected, dict) or not expected or not isinstance(actual, dict) or not actual or check.get('error'):
        return False
    observed_pass = all(key in actual and actual[key] == value for key, value in expected.items())
    return type(check.get('passed')) is bool and check['passed'] is observed_pass \
        and check.get('status') == ('passed' if observed_pass else 'failed')


def valid_actions(report: dict) -> bool:
    actions = report.get('actions')
    return isinstance(actions, list) and bool(actions) \
        and all(isinstance(action, dict) and action.get('delivered') is True for action in actions)


def complete_observations(report: dict) -> bool:
    checks = report.get('checks', [])
    return isinstance(checks, list) and len(checks) == len(TASKS) \
        and {c.get('id') for c in checks} == set(TASKS) \
        and all(valid_observation(check) for check in checks) and valid_actions(report)


def evidence_files_present(report: dict, folder: Path) -> bool:
    """Validate actual before/after captures and acknowledged commands at import."""
    def record(name: str) -> dict:
        if not isinstance(name, str) or not name:
            raise ValueError('Missing evidence path')
        path = (folder / name).resolve()
        if not path.is_relative_to(folder.resolve()) or not path.is_file():
            raise ValueError('Evidence file is missing or outside run')
        return read(path)
    try:
        if not valid_actions(report):
            return False
        for action in report['actions']:
            for side in ('before', 'after'):
                frame = record(action.get(side))
                if not frame.get('nodes') or frame.get('bundle') != 'cn.lancenas.joplinhap' \
                        or frame.get('foreground_verified') is not True:
                    return False
            argv = action.get('argv')
            if not isinstance(argv, list) or not argv:
                return False
            commands = [argv] if isinstance(argv[0], str) else argv
            logs = action.get('command_logs', [action.get('command_log')])
            if len(commands) != len(logs):
                return False
            for command, log in zip(commands, logs):
                observed = record(log)
                if (not isinstance(command, list) or not command or not all(isinstance(v, str) for v in command)
                        or observed.get('argv', [])[1:3] != ['-t', '127.0.0.1:15557']
                        or observed.get('argv', [])[3:] != command or observed.get('returncode') != 0
                        or observed.get('error') or 'No Error' not in observed.get('stdout', '')):
                    return False
        return True
    except (ValueError, TypeError, KeyError, AttributeError, OSError):
        return False


def acceptance(before: dict, after: dict, original_hashes: dict, candidate_hashes: dict,
               build: dict, current_hap_sha256: str, *, patch: dict | None = None) -> dict:
    original_checks, checks = before.get('checks', []), after.get('checks', [])
    guards = {
        'complete_business_baseline': complete_observations(before)
            and any(c.get('passed') is False for c in original_checks),
        'same_frozen_tests': bool(before.get('test_hashes')) and before['test_hashes'] == after.get('test_hashes'),
        'tests_unchanged': before.get('tests_unchanged') is True and after.get('tests_unchanged') is True,
        'sources_unchanged_during_runs': before.get('source_unchanged') is True and after.get('source_unchanged') is True,
        'original_preserved': bool(original_hashes) and original_hashes == before.get('source_hashes'),
        'candidate_is_retested_source': bool(candidate_hashes) and candidate_hashes == after.get('source_hashes'),
        'candidate_only_contains_exported_patch': bool(patch)
            and candidate_hashes == expected_candidate(before, patch),
        'build_matches_retested_source': bool(candidate_hashes) and candidate_hashes == build.get('source_hashes'),
        'current_hap_is_built_and_retested': bool(current_hap_sha256)
            and current_hap_sha256 == build.get('hap_sha256') == after.get('hap_sha256'),
        'all_eight_business_checks_pass': complete_observations(after)
            and all(c.get('passed') is True for c in checks),
        'actual_native_actions_present': valid_actions(after),
    }
    return {'accepted': all(guards.values()), 'guards': guards,
            'scope': 'Eight declared native phone business tasks only; tablet/desktop and full graphics unverified.',
            'collaboration': 'Attended current Codex response; zero independent model-service requests.'}


def prepare(baseline: Path, output: Path, candidate: Path) -> None:
    before = read(baseline)
    if (not complete_observations(before) or before.get('source_unchanged') is not True
            or before.get('tests_unchanged') is not True or not before.get('test_hashes')
            or not any(c.get('passed') is False for c in before.get('checks', []))):
        raise ValueError('An actual business failure is required; harness errors do not qualify')
    if not evidence_files_present(before, baseline.parent):
        raise ValueError('Actual native evidence/acknowledged action files are required')
    source = Path(before['source'])
    if tree_hashes(source, IGNORED_SOURCE_NAMES) != before['source_hashes']:
        raise ValueError('Original source has changed since baseline')
    if not before.get('tests_unchanged') or any(digest((ROOT / p).read_bytes()) != h
                                              for p, h in before['test_hashes'].items()):
        raise ValueError('Baseline tests no longer match')
    output.mkdir(parents=True, exist_ok=False)
    copy_source(source, candidate)
    prompt = build_prompt(candidate, list(EDITABLE), {'targets': {'harmony-phone': {'analysis': {
        'checks': before['checks']}}}, 'requirements': {'scope': before.get('scope'),
        'test_hashes': before['test_hashes'], 'business_contract': (ROOT /
        'docs/testing-first-20261018/harmony-business-contract.md').read_text(encoding='utf-8'),
        'evidence_root': str(baseline.parent)}},
        'source-and-evidence', match_policy='crlf-lf')
    prompt.update(created_at=timestamp(), baseline_report=str(baseline),
                  baseline_report_sha256=digest(baseline.read_bytes()), candidate=str(candidate),
                  original=str(source), collaboration='Attended Codex; no model API request',
                  test_contract='docs/testing-first-20261018/harmony-business-contract.md')
    write_json(output / 'model-handoff.json', prompt)
    write_json(output / 'baseline.json', before)
    print(json.dumps({'handoff': str(output / 'model-handoff.json'), 'candidate': str(candidate)}))


def apply(output: Path, response_path: Path) -> None:
    if (output / 'patch.json').exists():
        raise ValueError('Keep existing attempt; do not overwrite its patch')
    prompt, response = read(output / 'model-handoff.json'), read(response_path)
    source = Path(prompt['candidate'])
    if tree_hashes(source, IGNORED_SOURCE_NAMES) != read(output / 'baseline.json')['source_hashes']:
        raise ValueError('Candidate differs from exported baseline')
    edits = response.get('edits')
    if not isinstance(edits, list) or not edits or any(e.get('path') not in EDITABLE for e in edits):
        raise ValueError('Only supplied ArkUI pages may be edited')
    patch = make_patch(source, edits, 'attended-codex-harmony-report-response', match_policy='crlf-lf')
    write_json(output / 'model-response.json', response)
    write_json(output / 'patch.json', patch)
    (output / 'patch.diff').write_text(patch['diff'], encoding='utf-8')
    apply_patchset(source, patch)


def build(output: Path) -> None:
    source = Path(read(output / 'model-handoff.json')['candidate'])
    hashes = tree_hashes(source, IGNORED_SOURCE_NAMES)
    if hashes != expected_candidate(read(output / 'baseline.json'), read(output / 'patch.json')):
        raise ValueError('Candidate contains changes outside the exported patch')
    if (output / 'build.json').exists():
        raise ValueError('Keep the existing build; use a fresh attempt for another build')
    toolchain = read(ROOT / 'out/harmony-app-qualification-20261018/toolchain.json')
    os.environ.update(toolchain['session_environment'])
    raw = run_command(toolchain['command'], source, output / 'build-command.json', timeout=240)
    if b'BUILD SUCCESSFUL' not in raw or tree_hashes(source, IGNORED_SOURCE_NAMES) != hashes:
        raise ValueError('Build success/source stability not verified')
    hap = source / 'entry/build/default/outputs/default/entry-default-unsigned.hap'
    write_json(output / 'build.json', {'source': str(source), 'source_hashes': hashes,
                                    'hap': str(hap), 'hap_sha256': digest(hap.read_bytes()),
                                    'built_at': timestamp(), 'toolchain': toolchain})


def accept(output: Path, retest: Path) -> None:
    prompt, before, after, built = (read(output / 'model-handoff.json'), read(output / 'baseline.json'),
                                   read(retest), read(output / 'build.json'))
    patch = read(output / 'patch.json')
    # Re-read files at acceptance; previous green metadata alone cannot authorize changed bytes.
    result = acceptance(before, after, tree_hashes(Path(prompt['original']), IGNORED_SOURCE_NAMES),
                        tree_hashes(Path(prompt['candidate']), IGNORED_SOURCE_NAMES), built,
                        digest(Path(built['hap']).read_bytes()), patch=patch)
    result['guards']['test_files_still_frozen'] = all(digest((ROOT / p).read_bytes()) == h
                                                    for p, h in before['test_hashes'].items())
    result['guards']['baseline_report_unchanged'] = digest(Path(prompt['baseline_report']).read_bytes()) == prompt['baseline_report_sha256'] \
        and read(Path(prompt['baseline_report'])) == before
    result['guards']['baseline_native_evidence_present'] = evidence_files_present(before, Path(prompt['baseline_report']).parent)
    result['guards']['retest_native_evidence_present'] = evidence_files_present(after, retest.parent)
    current = tree_hashes(Path(prompt['candidate']), IGNORED_SOURCE_NAMES)
    result['guards']['current_patch_bytes_match'] = all(current.get(f['path']) == f['after_sha256']
                                                       for f in patch['files'])
    result['accepted'] = all(result['guards'].values())
    result.update(checked_at=timestamp(), retest=str(retest))
    write_json(output / 'acceptance.json', result)
    print(json.dumps(result, ensure_ascii=False))
    if not result['accepted']:
        raise SystemExit(2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'apply', 'build', 'accept'))
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--candidate', type=Path)
    parser.add_argument('--response', type=Path)
    parser.add_argument('--retest', type=Path)
    args = parser.parse_args()
    output = args.out.resolve()
    if not output.is_relative_to(ROOT / 'out'):
        parser.error('Output must remain under project/out')
    if args.phase == 'prepare':
        if args.baseline is None or args.candidate is None:
            parser.error('prepare needs --baseline and --candidate')
        prepare(args.baseline.resolve(), output, args.candidate.resolve())
    elif args.phase == 'apply':
        if args.response is None:
            parser.error('apply needs --response')
        apply(output, args.response.resolve())
    elif args.phase == 'build':
        build(output)
    else:
        if args.retest is None:
            parser.error('accept needs --retest')
        accept(output, args.retest.resolve())
