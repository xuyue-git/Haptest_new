"""Continue an explicitly stopped pilot without changing its frozen runner or answers."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import shutil
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))
import stage3_experiment as original
from haprepair.evidence import read_json, timestamp, write_json
from haprepair.experiment import model_identity, write_summary
from haprepair.pipeline import copy_source, tree_hashes, IGNORED_SOURCE_NAMES
from haprepair.repair import apply_patchset, digest, make_patch, request_model
from stage3_business import run_case


def retained_trials(frozen, previous):
    freeze = read_json(frozen / 'freeze.json')
    state = read_json(previous / 'experiment.json')
    if state['status'] != 'stopped-by-user' or state['freeze_sha256'] != digest((frozen / 'freeze.json').read_bytes()):
        raise ValueError('Previous run is not a stopped run of this freeze')
    allowed = {(spec['id'], mode) for spec in freeze['cases'] for mode in freeze['modes']}
    seen = set()
    for trial in state['trials']:
        key = (trial['case'], trial['mode'])
        if key not in allowed or key in seen or trial['outcome'] == 'running':
            raise ValueError('Invalid or duplicate retained trial')
        seen.add(key)
        folder = previous / trial['relative_dir']
        if not folder.resolve().is_relative_to(previous.resolve()):
            raise ValueError('Retained directory escapes previous run')
        if read_json(folder / 'trial.json') != trial or not (folder / 'model-response.json').is_file():
            raise ValueError('Retained trial evidence is missing or changed')
        prompt_name = trial['case'] + '/' + trial['mode'] + '.prompt.json'
        if digest((folder / 'prompt.json').read_bytes()) != freeze['prompts'][prompt_name]:
            raise ValueError('Retained prompt differs from the freeze')
    requests = list(previous.glob('*/*/model-request.json'))
    replies = list(previous.glob('*/*/model-response.json'))
    if len(requests) != state['stop']['requests_started'] or len(replies) != state['stop']['responses_received']:
        raise ValueError('Stopped request accounting does not match artifacts')
    return copy.deepcopy(state['trials']), len(requests), len(replies)


def verify_freeze(frozen):
    freeze = read_json(frozen / 'freeze.json')
    if (frozen / 'superseded.json').exists() or freeze['status'] != 'ready-browser-only':
        raise ValueError('Freeze is unavailable or superseded')
    if freeze['implementation_sha256'] != original.implementation_hashes():
        raise ValueError('Original frozen implementation changed')
    if tree_hashes(frozen / 'pristine', IGNORED_SOURCE_NAMES) != freeze['source_hashes']:
        raise ValueError('Frozen source changed')
    for name, expected in freeze['prompts'].items():
        if digest((frozen / name).read_bytes()) != expected:
            raise ValueError('Frozen prompt changed')
    if model_identity() != freeze['model']:
        raise ValueError('Model identity changed')
    return freeze


def run_trial(browser, frozen, output, freeze, spec, mode):
    # ponytail: preserve the original scoring code here; editing that runner invalidates its freeze.
    folder = output / spec['id'] / mode
    folder.mkdir(parents=True, exist_ok=False)
    copy_source(frozen / 'pristine', folder / 'source')
    trial = {'case':spec['id'], 'split':spec['split'], 'mode':mode, 'outcome':'running',
             'relative_dir':folder.relative_to(output).as_posix(), 'started_at':timestamp(), 'model_usage':None}
    started = time.monotonic()
    stage = 'model-error'
    try:
        prompt = read_json(frozen / spec['id'] / (mode + '.prompt.json'))
        write_json(folder / 'prompt.json', prompt)
        response = request_model(prompt, folder / 'model-response.json', timeout_seconds=600)
        write_json(folder / 'model-result.json', response)
        trial.update(model_usage=response['usage'], model_seconds=response['elapsed_seconds'])
        if response['usage']['prompt_tokens'] >= freeze['generation']['num_ctx'] - freeze['generation']['num_predict']:
            raise ValueError('Insufficient declared context headroom; trial retained as model error')
        edits = response['answer']['edits']
        if not edits:
            trial.update(outcome='no-proposal', reason=response['answer'].get('rationale', ''))
        else:
            stage = 'invalid-patch'
            if any(edit['path'] not in spec['editable'] for edit in edits):
                raise ValueError('Edit outside common allowlist')
            if tree_hashes(folder / 'source', IGNORED_SOURCE_NAMES) != freeze['source_hashes']:
                raise ValueError('Trial source changed during request')
            candidate = make_patch(folder / 'source', edits, 'stage3 real model; ' + mode, source_ranges=spec['ranges'])
            write_json(folder / 'candidate.patch.json', candidate)
            (folder / 'candidate.diff').write_text(candidate['diff'], encoding='utf-8')
            apply_patchset(folder / 'source', candidate)
            stage = 'regression-error'
            context = browser.new_context(viewport={'width':376, 'height':743}, timezone_id='Asia/Kuala_Lumpur')
            try:
                report, proof = run_case(context.new_page(), spec['id'], folder / 'source', folder / 'regression')
            finally:
                context.close()
            write_json(folder / 'regression/repair-evidence.json', report)
            allowed = {file['path']:file['after_sha256'] for file in candidate['files']}
            expected = dict(freeze['source_hashes'], **allowed)
            unchanged = tree_hashes(folder / 'source', IGNORED_SOURCE_NAMES) == expected
            passed = unchanged and not proof['page_errors'] and all(check['passed'] for check in proof['checks'])
            passed = passed and all(not target['analysis']['issues'] and not target['analysis']['unsupported'] for target in report['targets'].values())
            trial.update(outcome='pass' if passed else 'regression-failed',
                         reason='' if passed else 'Declared server/UI/layout or source integrity check failed', source_integrity=unchanged)
    except Exception as error:
        trial.update(outcome=stage, reason=repr(error))
        if (folder / 'model-response.json').is_file() and trial['model_usage'] is None:
            raw = read_json(folder / 'model-response.json')
            trial['model_usage'] = {'prompt_tokens':raw.get('prompt_eval_count'), 'completion_tokens':raw.get('eval_count')}
    trial['elapsed_seconds'] = round(time.monotonic() - started, 3)
    write_json(folder / 'trial.json', trial)
    return trial


def resume(frozen, previous, output, browser_version):
    from playwright.sync_api import sync_playwright
    freeze = verify_freeze(frozen)
    retained, prior_requests, prior_replies = retained_trials(frozen, previous)
    if output.exists():
        raise ValueError('Choose a fresh continuation output')
    previous_hashes = tree_hashes(previous)
    adapter_hash = digest(Path(__file__).read_bytes())
    output.mkdir(parents=True)
    for trial in retained:
        shutil.copytree(previous / trial['relative_dir'], output / trial['relative_dir'])
    amendment = {'schema':1, 'recorded_at':timestamp(), 'status':'checking',
                 'original_freeze':str(frozen), 'original_freeze_sha256':digest((frozen / 'freeze.json').read_bytes()),
                 'previous_run':str(previous), 'previous_artifacts_sha256':previous_hashes,
                 'adapter_sha256':adapter_hash, 'python':sys.version,
                 'original_browser_version':freeze['browser_version'], 'continuation_browser_version':browser_version,
                 'retained_trials':len(retained), 'remaining_slots':12-len(retained),
                 'previous_requests_started':prior_requests, 'previous_responses_received':prior_replies,
                 'prior_protocol_aborted_requests':freeze.get('prior_aborted_model_requests',0),
                 'cancelled_request_slots':[str(path.parent.relative_to(previous)) for path in previous.glob('*/*/model-request.json') if not (path.parent / 'trial.json').exists()],
                 'policy':'Keep original prompts, exact-match patch policy, oracles, order, budget and answers. Reissue only user-cancelled slots without replies; report all requests.',
                 'limits':['Chrome patch version and execution session changed; combined results are a continued pilot, not a uniform frozen evaluation.',
                           'Ten new requests only; do not rerun or repair the two retained failures.',
                           'Invalid-food queue oracle lacks the valid 20000 boundary control; no broad food-input correctness claim.']}
    write_json(output / 'amendment.json', amendment)
    state = {'schema':1, 'status':'checking', 'started_at':timestamp(), 'suite':{'modes':list(original.MODES)},
             'model':freeze['model'], 'expected_trials':12, 'trials':retained,
             'freeze_sha256':amendment['original_freeze_sha256'], 'validation':freeze['validation'],
             'design':'Continued pilot across two Chrome patch versions and sessions; retained failures unchanged.',
             'prior_aborted_model_requests':freeze.get('prior_aborted_model_requests',0),
             'prior_user_aborted_requests':prior_requests-prior_replies,
             'previous_requests_started':prior_requests, 'previous_responses_received':prior_replies,
             'continuation_requests_started':0, 'continuation_responses_received':0, 'active_trial':None}
    write_summary(output, state)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            try:
                if browser.version != browser_version:
                    raise ValueError('Continuation browser differs from the declared amendment')
                for spec in freeze['cases']:
                    print('RECHECK ' + spec['id'], flush=True)
                    context = browser.new_context(viewport={'width':376, 'height':743}, timezone_id='Asia/Kuala_Lumpur')
                    try:
                        report, proof = run_case(context.new_page(), spec['id'], frozen / 'pristine', output / 'recheck' / spec['id'])
                    finally:
                        context.close()
                    original.validate_baseline(spec['id'], proof)
                    write_json(output / 'recheck' / spec['id'] / 'repair-evidence.json', report)
                verify_freeze(frozen)
                amendment.update(status='ready', rechecked_at=timestamp())
                write_json(output / 'amendment.json', amendment)
                state['status'] = 'running'
                write_summary(output, state)
                seen = {(trial['case'], trial['mode']) for trial in retained}
                for index, spec in enumerate(freeze['cases']):
                    for mode in (original.MODES if index % 2 == 0 else tuple(reversed(original.MODES))):
                        if (spec['id'], mode) in seen:
                            continue
                        if freeze['implementation_sha256'] != original.implementation_hashes() or digest(Path(__file__).read_bytes()) != adapter_hash:
                            raise ValueError('Implementation changed between trials')
                        state['active_trial'] = {'case':spec['id'], 'mode':mode, 'started_at':timestamp()}
                        state['continuation_requests_started'] += 1
                        write_summary(output, state)
                        print('MODEL ' + spec['id'] + ' / ' + mode, flush=True)
                        trial = run_trial(browser, frozen, output, freeze, spec, mode)
                        state['trials'].append(trial)
                        folder = output / trial['relative_dir']
                        state['continuation_responses_received'] += int((folder / 'model-response.json').is_file())
                        state['active_trial'] = None
                        write_summary(output, state)
                        print('RESULT ' + spec['id'] + ' / ' + mode + ': ' + trial['outcome'], flush=True)
            finally:
                browser.close()
        if tree_hashes(previous) != previous_hashes:
            raise ValueError('Previous artifacts changed during continuation')
        state.update(status='complete-continued-pilot', completed_at=timestamp(), previous_artifacts_unchanged=True)
    except Exception as error:
        state.update(status='continuation-failed', error=repr(error), completed_at=timestamp())
        raise
    finally:
        write_summary(output, state)
    return state


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frozen', type=Path, required=True)
    parser.add_argument('--previous', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--browser-version', required=True)
    args = parser.parse_args()
    result = resume(args.frozen.resolve(), args.previous.resolve(), args.out.resolve(), args.browser_version)
    print(json.dumps({'status':result['status'], 'trials':len(result['trials'])}), flush=True)
