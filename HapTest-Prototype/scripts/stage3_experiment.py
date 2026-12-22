"""Frozen one-shot business/layout contrast, isolated static files and fresh accounts."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'scripts'))
from stage3_business import DOCUMENT, REQUIREMENTS, run_case
from haprepair.evidence import read_json, timestamp, write_json
from haprepair.experiment import model_identity, write_summary
from haprepair.pipeline import copy_source, tree_hashes, IGNORED_SOURCE_NAMES
from haprepair.repair import apply_patchset, build_prompt, digest, failure_detail, make_patch, ModelResponseError, request_model

MODES=('source-only','source-and-evidence','source-and-diagnosis')
PLATFORM='src/main/resources/static/js/platform.js'
CSS='src/main/resources/static/css/harmony.css'
SPECS=[{'id':'invalid-food-queue','split':'development','files':[DOCUMENT,PLATFORM],
        'ranges':{DOCUMENT:[[2580,2730],[3170,3355]]},'editable':[DOCUMENT,PLATFORM]},
       {'id':'negative-goal','split':'development','files':[DOCUMENT,PLATFORM],
        'ranges':{DOCUMENT:[[4136,4300]]},'editable':[DOCUMENT]},
       {'id':'profile-delayed-response','split':'development','files':[DOCUMENT,PLATFORM],
        'ranges':{DOCUMENT:[[3810,4140]]},'editable':[DOCUMENT,PLATFORM]},
       {'id':'calendar-calorie-collision','split':'development','files':[DOCUMENT,CSS],
        'ranges':{DOCUMENT:[[1190,1380],[3510,3685]]},'editable':[DOCUMENT,CSS]}]


def implementation_hashes():
    paths=[*list((ROOT/'haprepair').glob('*.py')),*list((ROOT/'haprepair').glob('*.js')),
           ROOT/'scripts/stage2_business.py',ROOT/'scripts/stage3_business.py',Path(__file__)]
    return {path.relative_to(ROOT).as_posix():digest(path.read_bytes()) for path in paths}


def validate_baseline(case, proof):
    checks=proof.get('checks',[])
    if proof.get('error') or proof.get('page_errors') or not checks or not any(check['passed'] is False for check in checks):
        raise ValueError('Baseline is invalid or lacks the declared failure')
    data=checks[0]['actual']
    healthy=True
    if case=='profile-delayed-response':
        healthy=data['server_saved'] and data['eventual_success']
    elif case=='negative-goal':
        healthy=data['after_positive']==2200
    elif case=='invalid-food-queue':
        healthy=data['invalid_server_absent'] and any(check.get('id')=='food-upper-bound' and check['passed'] is True for check in checks)
    elif case=='calendar-calorie-collision':
        healthy=len(checks)==3 and checks[1]['passed'] and checks[2]['passed']
    if not healthy:
        raise ValueError('Baseline healthy control did not pass; oracle/state must be checked before requests')


def conditions(source, spec, report):
    prompts={}
    raw=copy.deepcopy(report)
    for control in raw.get('healthy_controls',[]):
        for check in control.get('checks',[]):
            check.pop('runtime_trace',None)
    for target in raw['targets'].values():
        for check in target['checks']:
            check.pop('runtime_trace',None)
        for issue in target['analysis']['issues']:
            issue.pop('source_candidates',None)
    for mode in MODES:
        prompt=build_prompt(source,spec['files'],raw if mode=='source-and-evidence' else report,
                            mode,source_ranges=spec['ranges'],match_policy='crlf-lf')
        prompt['messages'][0]['content']+=' Edit only: '+', '.join(spec['editable'])+'. Preserve registration, login, positive-value persistence and all declared checks.'
        prompts[mode]=prompt
    payloads=[json.loads(prompt['messages'][1]['content']) for prompt in prompts.values()]
    if any(payload['files']!=payloads[0]['files'] or payload['requirements']!=payloads[0]['requirements'] for payload in payloads):
        raise ValueError('Conditions do not share source excerpts and requirements')
    findings=payloads[2]['diagnosis']['findings']
    if not findings or any(not finding['source_candidates'] for finding in findings):
        raise ValueError('Diagnosis condition lacks a grounded finding; no fallback allowed')
    if len({digest(json.dumps(prompt['messages'],sort_keys=True).encode()) for prompt in prompts.values()})!=3:
        raise ValueError('Duplicate condition inputs')
    return prompts


def prepare(source, output):
    from playwright.sync_api import sync_playwright
    if output.exists():
        raise ValueError('Choose a fresh preparation output; failures are preserved')
    output.mkdir(parents=True)
    pristine=output/'pristine';copy_source(source,pristine)
    state={'schema':1,'status':'preparing','started_at':timestamp(),'cases':SPECS,
           'protocol_revision':3,'replacement_match_policy':'crlf-lf',
           'line_ending_scope':'matched fragment; preserve all untouched bytes; reject mixed fragment or ambiguous inserted newline',
           'prior_aborted_model_requests':0,'prior_model_responses_received':0,
           'source_hashes':tree_hashes(pristine,IGNORED_SOURCE_NAMES),
           'implementation_sha256':implementation_hashes(),'prompts':{},
           'model':model_identity(),'modes':list(MODES),'model_timeout_seconds':600,
           'generation':{'temperature':0,'seed':7,'think':False,'num_ctx':16384,'num_predict':2500},
           'requests_per_case_per_mode':1,'expected_trials':12,'model_retries':0,'manual_answer_edits':0,
           'diagnosis_fallback_allowed':False,
           'validation':'Real Chrome UI/server checks; not Android/Harmony model-repair validation',
           'limits':['One application cluster; not independent application-level samples',
                     'All four cases have now been observed in model outputs; development only, no untouched holdout',
                     'Common excerpts selected from task-related source before requests; source-only also receives this narrowing',
                     'Inspection output schema/checklist differs in the diagnosis condition',
                     'Controlled 2500ms delay and high-calorie boundary inputs',
                     'Text rectangle/font threshold is a declared geometry check, not a human readability study']}
    write_json(output/'preparation.json',state)
    try:
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch(channel='chrome',headless=True)
            state['browser_version']=browser.version
            try:
                for spec in SPECS:
                    print('BASELINE '+spec['id'],flush=True)
                    context=browser.new_context(viewport={'width':376,'height':743},timezone_id='Asia/Kuala_Lumpur')
                    try:
                        report,proof=run_case(context.new_page(),spec['id'],pristine,output/spec['id']/'baseline')
                    finally:
                        context.close()
                    validate_baseline(spec['id'],proof)
                    write_json(output/spec['id']/'baseline/repair-evidence.json',report)
                    prompts=conditions(pristine,spec,report)
                    for mode,prompt in prompts.items():
                        path=output/spec['id']/(mode+'.prompt.json');write_json(path,prompt)
                        state['prompts'][path.relative_to(output).as_posix()]=digest(path.read_bytes())
            finally:
                browser.close()
        if state['implementation_sha256']!=implementation_hashes() or state['source_hashes']!=tree_hashes(pristine,IGNORED_SOURCE_NAMES):
            raise ValueError('Source or implementation changed during preparation')
        state.update(status='ready-browser-only',completed_at=timestamp())
        write_json(output/'freeze.json',state)
    except Exception as error:
        state.update(status='preparation-failed',error=repr(error))
        raise
    finally:
        write_json(output/'preparation.json',state)
    return state


def run(frozen, output):
    from playwright.sync_api import sync_playwright
    freeze=read_json(frozen/'freeze.json')
    if (frozen/'superseded.json').exists():
        raise ValueError('This protocol was superseded; use a freshly verified freeze')
    if freeze['status']!='ready-browser-only' or freeze['implementation_sha256']!=implementation_hashes():
        raise ValueError('Frozen implementation is unavailable or changed')
    if tree_hashes(frozen/'pristine',IGNORED_SOURCE_NAMES)!=freeze['source_hashes']:
        raise ValueError('Frozen source changed')
    if model_identity()!=freeze['model']:
        raise ValueError('Model digest/server version changed')
    for name,expected in freeze['prompts'].items():
        if digest((frozen/name).read_bytes())!=expected:
            raise ValueError('Frozen prompt changed')
    if output.exists():
        raise ValueError('Choose a fresh experiment output; no overwriting/resuming requests')
    output.mkdir(parents=True)
    state={'schema':1,'status':'running','started_at':timestamp(),'suite':{'modes':list(MODES)},
           'protocol_revision':freeze['protocol_revision'],'replacement_match_policy':freeze['replacement_match_policy'],
           'prior_aborted_model_requests':freeze.get('prior_aborted_model_requests',0),
           'model':freeze['model'],'expected_trials':12,'trials':[],
           'freeze_sha256':digest((frozen/'freeze.json').read_bytes()),'validation':freeze['validation'],
           'design':'One unedited model reply per fresh-source case/condition; one application, four previously observed development cases.'}
    write_summary(output,state)
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(channel='chrome',headless=True)
        try:
            if browser.version!=freeze['browser_version']:
                raise ValueError('Browser version changed')
            for index,spec in enumerate(freeze['cases']):
                for mode in (MODES if index%2==0 else tuple(reversed(MODES))):
                    if freeze['implementation_sha256']!=implementation_hashes():
                        raise ValueError('Implementation changed between trials')
                    folder=output/spec['id']/mode;folder.mkdir(parents=True)
                    copy_source(frozen/'pristine',folder/'source')
                    trial={'case':spec['id'],'split':spec['split'],'mode':mode,'outcome':'running',
                           'relative_dir':folder.relative_to(output).as_posix(),'started_at':timestamp(),'model_usage':None}
                    started=time.monotonic();stage='model-error'
                    try:
                        prompt=read_json(frozen/spec['id']/(mode+'.prompt.json'));write_json(folder/'prompt.json',prompt)
                        print('MODEL '+spec['id']+' / '+mode,flush=True)
                        response=request_model(prompt,folder/'model-response.json',timeout_seconds=600)
                        write_json(folder/'model-result.json',response)
                        trial.update(model_usage=response['usage'],model_seconds=response['elapsed_seconds'])
                        if response['usage']['prompt_tokens']>=freeze['generation']['num_ctx']-freeze['generation']['num_predict']:
                            raise ModelResponseError('context-headroom','Insufficient declared context headroom; trial retained as model error')
                        edits=response['answer']['edits']
                        if not edits:
                            trial.update(outcome='no-proposal',reason=response['answer'].get('rationale',''))
                        else:
                            stage='invalid-patch'
                            if any(edit['path'] not in spec['editable'] for edit in edits):
                                raise ValueError('Edit outside common allowlist')
                            if tree_hashes(folder/'source',IGNORED_SOURCE_NAMES)!=freeze['source_hashes']:
                                raise ValueError('Trial source changed during request')
                            candidate=make_patch(folder/'source',edits,'stage3 real model; '+mode,source_ranges=spec['ranges'],
                                                 match_policy=freeze['replacement_match_policy'])
                            write_json(folder/'candidate.patch.json',candidate)
                            (folder/'candidate.diff').write_text(candidate['diff'],encoding='utf-8')
                            apply_patchset(folder/'source',candidate)
                            stage='regression-error'
                            context=browser.new_context(viewport={'width':376,'height':743},timezone_id='Asia/Kuala_Lumpur')
                            try:
                                report,proof=run_case(context.new_page(),spec['id'],folder/'source',folder/'regression')
                            finally:
                                context.close()
                            write_json(folder/'regression/repair-evidence.json',report)
                            allowed={file['path']:file['after_sha256'] for file in candidate['files']}
                            expected=dict(freeze['source_hashes'],**allowed)
                            unchanged=tree_hashes(folder/'source',IGNORED_SOURCE_NAMES)==expected
                            passed=unchanged and not proof['page_errors'] and all(check['passed'] for check in proof['checks'])
                            passed=passed and all(not target['analysis']['issues'] and not target['analysis']['unsupported'] for target in report['targets'].values())
                            trial.update(outcome='pass' if passed else 'regression-failed',reason='' if passed else 'Declared server/UI/layout or source integrity check failed',source_integrity=unchanged)
                    except Exception as error:
                        trial.update(outcome=stage,reason=repr(error),**failure_detail(error,stage,(folder/'model-response.json').is_file()))
                        if (folder/'model-response.json').is_file() and trial['model_usage'] is None:
                            try:
                                raw=read_json(folder/'model-response.json')
                                trial['model_usage']={'prompt_tokens':raw.get('prompt_eval_count'),'completion_tokens':raw.get('eval_count')}
                            except (ValueError,AttributeError):
                                pass  # Raw malformed replies remain inspectable; token usage is unknown.
                    trial['response_received']=(folder/'model-response.json').is_file()
                    trial['elapsed_seconds']=round(time.monotonic()-started,3)
                    write_json(folder/'trial.json',trial);state['trials'].append(trial);write_summary(output,state)
                    print('RESULT '+spec['id']+' / '+mode+': '+trial['outcome'],flush=True)
        finally:
            browser.close()
    state.update(status='complete',completed_at=timestamp());write_summary(output,state)
    return state


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','run'])
    parser.add_argument('--source',type=Path)
    parser.add_argument('--frozen',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    if args.action=='prepare':
        if not args.source:parser.error('--source is required for preparation')
        result=prepare(args.source.resolve(),args.out.resolve())
    else:
        if not args.frozen:parser.error('--frozen is required for running')
        result=run(args.frozen.resolve(),args.out.resolve())
    print(json.dumps({'status':result['status'],'trials':len(result.get('trials',[]))}))


if __name__=='__main__':
    main()
