"""Immutable common-schema three-condition pilot. One request per frozen position."""
import argparse
import csv
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import time
import urllib.parse
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from stage4_business import run_case
from stage4_protocol import FILES,MODES
from haprepair.evidence import read_json,write_json,timestamp
from haprepair.experiment import model_identity,summarize
from haprepair.pipeline import copy_source,tree_hashes
from haprepair.repair import request_model,make_patch,apply_patchset,digest,failure_detail,ModelResponseError


def implementation():
    paths=[*(ROOT/'haprepair').glob('*.py'),*(ROOT/'haprepair').glob('*.js'),
           *(ROOT/'scripts').glob('stage4_*.py'),ROOT/'Start-ResearchEnvironment.ps1']
    return {p.relative_to(ROOT).as_posix():digest(p.read_bytes()) for p in paths}


def runtime_state():
    """Private endpoint only; never unload or reconfigure the shared model."""
    endpoint=os.environ.get('HAPREPAIR_API_URL','')
    parts=urllib.parse.urlsplit(endpoint)
    if endpoint!='http://127.0.0.1:11435/api/chat':raise ValueError('Stage four requires its isolated loopback port 11435')
    with urllib.request.urlopen(urllib.parse.urlunsplit((parts.scheme,parts.netloc,'/api/ps','','')),timeout=5) as response:
        models=json.load(response)['models']
    # ponytail: Windows stdlib memory query; no new monitoring service.
    import ctypes
    class Memory(ctypes.Structure):
        _fields_=[('length',ctypes.c_ulong),('load',ctypes.c_ulong),
                  *[(name,ctypes.c_ulonglong) for name in ('total','available','page_total','page_available','virtual_total','virtual_available','extended')]]
    memory=Memory();memory.length=ctypes.sizeof(memory)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):raise OSError('Cannot read current memory')
    return {'at':timestamp(),'api_url':endpoint,'free_gib':round(memory.available/2**30,3),'models':models}


def require_runtime(state):
    models=state['models']
    if state['api_url']!='http://127.0.0.1:11435/api/chat' or len(models)!=1:
        raise ValueError('Isolated loaded model required; no shared service fallback')
    model=models[0]
    if (model['name']!='qwen3.5:4b' or model['context_length']!=16384 or
        model['digest']!='2a654d98e6fba55d452b7043684e9b57a947e393bbffa62485a7aac05ee4eefd' or
        model['size_vram']<1024**3 or state['free_gib']<1):
        raise ValueError('Need frozen 4B/16K GPU model and at least 1 GiB available RAM; defer without a model request')


def candidate_integrity(source,pristine,patch):
    expected=tree_hashes(pristine)
    expected.update({file['path']:file['after_sha256'] for file in patch['files']})
    return tree_hashes(source,{'.haprepair-backups'})==expected


def trial_failure(error,stage,folder):
    received=(folder/'model-response.json').is_file()
    record={'outcome':stage,'reason':repr(error),**failure_detail(error,stage,received)}
    if stage=='invalid-patch' and str(error)=='Model abstained; no candidate':record['failure_kind']='model-abstention'
    return record


def previous_state(previous,packet):
    prior=read_json(previous/'experiment.json')
    if 'active' in prior:
        if (prior.get('error')!='TypeError("failure_detail() missing 1 required positional argument: \'response_received\'")' or
            prior['generation_requests']!=len(prior['trials'])+1):
            raise ValueError('Unknown interrupted request; no automatic recovery or regeneration')
        active=prior['active'];spec=next(spec for spec in packet['cases'] if spec['id']==active['case'])
        folder=previous/spec['id']/active['mode']
        result=read_json(folder/'model-result.json');raw=read_json(folder/'model-response.json')
        if (result['answer']!=json.loads(raw['message']['content']) or result['answer']['edits'] or
            (folder/'candidate.patch.json').exists() or
            tree_hashes(folder/'source')!=tree_hashes(Path(prior['freeze_path'])/'pristine'/spec['app'])):
            raise ValueError('Recovery supports only a saved, untouched abstention')
        row={'case':spec['id'],'app':spec['app'],'split':spec['split'],'mode':active['mode'],
             'relative_dir':spec['id']+'/'+active['mode'],'model_usage':result['usage'],'model_seconds':result['elapsed_seconds'],
             'elapsed_seconds':round((datetime.fromisoformat(prior['completed_at'])-datetime.fromisoformat(active['started_at'])).total_seconds(),3),
             'recovered_from_saved_response':True,**trial_failure(ValueError('Model abstained; no candidate'),'invalid-patch',folder)}
        prior['trials'].append(row);prior['responses_received']+=1;prior.pop('active')
    validate_previous(prior,packet)
    return prior


def validate_previous(state,packet):
    allowed={(case['id'],mode) for case in packet['cases'] for mode in packet['modes']}
    positions=[(trial['case'],trial['mode']) for trial in state['trials']]
    if (state['model']!=packet['model'] or state['expected_trials']!=packet['expected_trials'] or
        len(set(positions))!=len(positions) or not set(positions).issubset(allowed) or
        state['generation_requests']!=len(positions) or 'active' in state or
        state['responses_received']!=sum(bool(trial['response_received']) for trial in state['trials'])):
        raise ValueError('Previous positions must be unique and fully accounted; unfinished calls need a separate audit')


def freeze(prepared,output,native,runtime_record,previous=None):
    if output.exists():raise ValueError('Fresh freeze directory required')
    prepared_state=read_json(prepared/'preparation.json')
    if prepared_state['status']!='qualified-web-native-pending' or prepared_state['generation_requests']!=0:
        raise ValueError('Need untouched qualified preparation')
    if prepared_state['source_hashes']!=tree_hashes(prepared/'pristine'):raise ValueError('Prepared source changed')
    qualifications={}
    for platform,path in native.items():
        packet=read_json(path/'qualification.json')
        available=packet['status']=='qualified' and len(packet['apps'])==2
        unavailable=(platform=='harmony' and packet['status']=='unavailable-kernel-panic' and packet.get('generation_requests')==0)
        if packet['platform']!=platform or not (available or unavailable):
            raise ValueError('Need real qualification or an explicit pre-generation Harmony kernel-panic exception')
        qualifications[platform]={'path':str(path),'sha256':digest((path/'qualification.json').read_bytes()),
            'scope':packet['scope'],'qualified':available,'apps':[{k:a[k] for k in ('app','viewport','browser_version','loaded_source_matches','passed')} for a in packet['apps']]}
    current_runtime=runtime_state();require_runtime(current_runtime)
    runtime=read_json(runtime_record)
    if runtime['repair_generation_requests']!=0 or runtime['empty_load_requests']!=1:
        raise ValueError('Runtime qualification must precede repair generations')
    output.mkdir(parents=True);copy_source(prepared/'pristine',output/'pristine')
    state=dict(prepared_state,status='frozen',frozen_at=timestamp(),prepared_path=str(prepared),
        native_qualification=qualifications,protocol_revision=4.3,common_output_contract=True,
        replacement_match_policy='crlf-lf',model=model_identity(),implementation_sha256=implementation(),
        generation={'temperature':0,'seed':7,'think':False,'num_ctx':16384,'num_predict':2500},
        requests_per_position=1,model_retries=0,expected_trials=12,model_timeout_seconds=600,
        manual_answer_edits=0,source_ranges={},case_order=[c['id'] for c in prepared_state['cases']],
        order_policy='Rotate the three conditions by case index; development cases first. Inference calls are independent, without score feedback.',
        api_url=current_runtime['api_url'],runtime_qualification=runtime,current_runtime=current_runtime,
        cache_policy='Private GPU service; one empty unscored preload. All cases share its loaded model; prompt cache/order and concurrent user CPU work confound timing.',
        native_candidate_scope='Only after a genuine web candidate passes; research WebView delivery is not a new native application build or IME acceptance.')
    state['native_gate']='Android application delivery qualified; Harmony unavailable from a recorded guest kernel panic. Web-only scoring; cross-platform acceptance remains incomplete.'
    state['browser_policy']='Version checked once; a fresh browser is launched only for each actual candidate regression and closed before the next inference. RAM pressure still varies.'
    if previous:
        prior=previous_state(previous,state)
        old=read_json(Path(prior['freeze_path'])/'freeze.json')
        if (prior['status']!='interrupted-preserved' or old['prompts']!=state['prompts'] or
            old['source_hashes']!=state['source_hashes'] or old['generation']!=state['generation'] or
            digest((Path(prior['freeze_path'])/'freeze.json').read_bytes())!=prior['freeze_sha256']):
            raise ValueError('Continuation requires the identical frozen inputs and preserved old freeze')
        state['previous']={'path':str(previous),'sha256':tree_hashes(previous),'freeze_sha256':prior['freeze_sha256'],
            'retained_positions':[(trial['case'],trial['mode']) for trial in prior['trials']],
            'recovered_trials':[trial for trial in prior['trials'] if trial.get('recovered_from_saved_response')],
            'reason':'Preserve completed positions, including a saved abstention whose record failed from a missing failure_detail argument. No answer edit or repeat request. Browser lifetime and backup-aware integrity revision are disclosed.'}
    for name,sha in state['implementation_sha256'].items():
        path=output/'implementation-snapshot'/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes((ROOT/name).read_bytes())
    for case,modes in state['prompts'].items():
        for mode,record in modes.items():
            original=prepared/record['path']
            if digest(original.read_bytes())!=record['sha256']:raise ValueError('Prompt changed')
            path=output/record['path'];path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(original.read_bytes())
    write_json(output/'freeze.json',state)
    print('FROZEN '+digest((output/'freeze.json').read_bytes()),flush=True)


def save(output,state):
    state['summary']=summarize(state['trials'],MODES);write_json(output/'experiment.json',state)
    columns=['case','app','split','mode','outcome','failure_kind','response_received','elapsed_seconds','model_seconds','prompt_tokens','completion_tokens','reason']
    with (output/'results.csv').open('w',encoding='utf-8-sig',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=columns);writer.writeheader()
        for row in state['trials']:
            usage=row.get('model_usage') or {}
            writer.writerow({key:usage.get(key) if key.endswith('_tokens') else row.get(key,'') for key in columns})


def run(frozen,output):
    from playwright.sync_api import sync_playwright
    packet=read_json(frozen/'freeze.json');frozen_sha=digest((frozen/'freeze.json').read_bytes())
    if output.exists():raise ValueError('Fresh run required; no implicit retries')
    if packet['implementation_sha256']!=implementation() or packet['source_hashes']!=tree_hashes(frozen/'pristine'):
        raise ValueError('Frozen implementation or source changed')
    if packet['model']!=model_identity():raise ValueError('Model identity differs from freeze')
    if packet['api_url']!=os.environ.get('HAPREPAIR_API_URL'):raise ValueError('Frozen endpoint changed')
    output.mkdir(parents=True)
    state={'status':'running','started_at':timestamp(),'freeze_path':str(frozen),'freeze_sha256':frozen_sha,
        'model':packet['model'],'expected_trials':packet['expected_trials'],'generation_requests':0,'responses_received':0,
        'trials':[],'manual_answer_edits':0,'old_score_edits':0}
    if packet.get('previous'):
        previous=Path(packet['previous']['path'])
        if tree_hashes(previous)!=packet['previous']['sha256']:raise ValueError('Previous records changed')
        prior=previous_state(previous,packet)
        for trial in prior['trials']:
            relative=trial['case']+'/'+trial['mode']
            if trial['relative_dir']!=relative:raise ValueError('Unexpected retained trial path')
            shutil.copytree(previous/relative,output/relative)
            if trial.get('recovered_from_saved_response') and not (output/relative/'trial.json').exists():
                write_json(output/relative/'trial.json',trial)
        state.update(trials=prior['trials'],generation_requests=prior['generation_requests'],
                     responses_received=prior['responses_received'],retained_trial_positions=packet['previous']['retained_positions'])
    completed={(trial['case'],trial['mode']) for trial in state['trials']}
    save(output,state)
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome',headless=True)
            try:
                if browser.version!=packet['browser_version']:raise ValueError('Browser version changed')
            finally:browser.close()
            # ponytail: no idle browser during inference; start only when a candidate needs regression.
            for case_index,spec in enumerate(packet['cases']):
                order=MODES[case_index%3:]+MODES[:case_index%3]
                for mode in order:
                    if (spec['id'],mode) in completed:continue
                    folder=output/spec['id']/mode;folder.mkdir(parents=True)
                    source=folder/'source';copy_source(frozen/'pristine'/spec['app'],source)
                    record=packet['prompts'][spec['id']][mode];path=frozen/record['path']
                    if digest(path.read_bytes())!=record['sha256']:raise ValueError('Frozen prompt changed')
                    prompt=read_json(path)
                    resources=runtime_state();write_json(folder/'runtime-before.json',resources);require_runtime(resources)
                    trial={'case':spec['id'],'app':spec['app'],'split':spec['split'],'mode':mode,
                        'relative_dir':folder.relative_to(output).as_posix(),'response_received':False}
                    stage='model-error';started=time.monotonic()
                    state['active']={'case':spec['id'],'mode':mode,'started_at':timestamp()}
                    state['generation_requests']+=1;save(output,state)
                    print('REQUEST '+spec['id']+' / '+mode,flush=True)
                    try:
                        result=request_model(prompt,folder/'model-response.json',timeout_seconds=packet['model_timeout_seconds'])
                        write_json(folder/'model-result.json',result)
                        trial.update(response_received=True,model_usage=result['usage'],model_seconds=result['elapsed_seconds'])
                        if result['usage'].get('prompt_tokens',0)>13884:
                            raise ModelResponseError('context-budget','Input/output context budget risk; preserved response not applied')
                        stage='invalid-patch'
                        if not result['answer']['edits']:raise ValueError('Model abstained; no candidate')
                        if any(edit['path'] not in FILES[spec['app']] for edit in result['answer']['edits']):raise ValueError('Edit outside common allowlist')
                        patch=make_patch(source,result['answer']['edits'],'real-model stage-four candidate',match_policy='crlf-lf')
                        write_json(folder/'candidate.patch.json',patch);apply_patchset(source,patch)
                        stage='regression-error'
                        browser=p.chromium.launch(channel='chrome',headless=True)
                        try:
                            if browser.version!=packet['browser_version']:raise ValueError('Browser version changed')
                            report,proof=run_case(browser,spec,source,folder/'regression')
                        finally:browser.close()
                        integrity=candidate_integrity(source,frozen/'pristine'/spec['app'],patch)
                        passed=integrity and proof['source_unchanged'] and not proof['page_errors'] and all(c['passed'] for c in proof['checks'])
                        trial.update(outcome='pass' if passed else 'regression-failed',source_integrity=integrity,
                            checks=[{'id':c['id'],'passed':c['passed'],'actual':c['actual']} for c in proof['checks']],page_errors=proof['page_errors'])
                    except Exception as error:
                        trial.update(trial_failure(error,stage,folder))
                    trial['response_received']=(folder/'model-response.json').is_file()
                    state['responses_received']+=int(trial['response_received'])
                    trial['elapsed_seconds']=round(time.monotonic()-started,3)
                    write_json(folder/'trial.json',trial);state['trials'].append(trial);state.pop('active',None);save(output,state)
                    print('RESULT '+spec['id']+' / '+mode+': '+trial['outcome'],flush=True)
        state['status']='complete-continued-web-pilot' if packet.get('previous') else 'complete-web-pilot'
    except BaseException as error:
        state.update(status='interrupted-preserved',error=repr(error));raise
    finally:
        state.update(completed_at=timestamp(),frozen_source_unchanged=packet['source_hashes']==tree_hashes(frozen/'pristine'),
                     freeze_unchanged=frozen_sha==digest((frozen/'freeze.json').read_bytes()))
        save(output,state)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='action',required=True)
    prep=sub.add_parser('freeze');prep.add_argument('--prepared',type=Path,required=True);prep.add_argument('--out',type=Path,required=True)
    prep.add_argument('--android',type=Path,required=True);prep.add_argument('--harmony',type=Path,required=True)
    prep.add_argument('--runtime',type=Path,required=True)
    prep.add_argument('--previous',type=Path)
    execute=sub.add_parser('run');execute.add_argument('--frozen',type=Path,required=True);execute.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    if args.action=='freeze':freeze(args.prepared.resolve(),args.out.resolve(),{'android':args.android.resolve(),'harmony':args.harmony.resolve()},args.runtime.resolve(),args.previous.resolve() if args.previous else None)
    else:run(args.frozen.resolve(),args.out.resolve())
