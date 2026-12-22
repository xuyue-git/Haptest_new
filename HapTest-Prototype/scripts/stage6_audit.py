"""Audit saved new-case bytes and prompt fairness; no browser/device/model calls."""
from pathlib import Path
import copy
import hashlib
import json
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts')]
from haprepair.evidence import read_json,write_json,timestamp
from haprepair.pipeline import tree_hashes
from haprepair.repair import digest
from stage6_business import SPECS,FILES,RUNTIME
from stage4_protocol import MODES

FROZEN=ROOT/'out/stage6-case-freeze-v1-20261011'
FREEZE_SHA='8762b6a3be5691a3f435d83ab07c2fa0547b459af6113a33ea8b8ce9caa7a6f5'


def common_contract(prompts):
    common=[]
    for mode in MODES:
        prompt=prompts[mode]
        if prompt['condition']!=mode:return False
        payload=json.loads(prompt['messages'][1]['content'])
        common.append((prompt['messages'][0]['content'],
            {key:value for key,value in payload.items() if key not in ('runtime_evidence','diagnosis')}))
        if ('runtime_evidence' in payload)!=(mode=='source-and-evidence'):return False
        if ('diagnosis' in payload)!=(mode=='source-and-diagnosis'):return False
    return common[0]==common[1]==common[2]


def audit():
    state=read_json(FROZEN/'freeze.json');checks={}
    checks['freeze_identity']=digest((FROZEN/'freeze.json').read_bytes())==FREEZE_SHA
    checks['no_formal_model_execution']=state['generation_requests']==0 and not state['formal_execution_allowed'] and state['status']=='case-frozen-model-lock-pending'
    checks['two_application_clusters']=len({row['app'] for row in state['cases']})==2 and state['cases']==SPECS
    checks['pristine_bytes']=tree_hashes(FROZEN/'pristine')==state['source_hashes']
    checks['frozen_runtime_bytes']=tree_hashes(FROZEN/'runtime')==state['runtime_sha256']
    checks['active_runtime_bytes']=tree_hashes(RUNTIME)==state['runtime_sha256']
    checks['active_implementation_bytes']=all(digest((ROOT/name).read_bytes())==sha for name,sha in state['implementation_sha256'].items())
    checks['snapshot_implementation_bytes']=all(digest((FROZEN/'implementation-snapshot'/name).read_bytes())==sha for name,sha in state['implementation_sha256'].items())
    verified=0; sizes={}
    for spec in SPECS:
        case=spec['id'];source=FROZEN/'pristine'/spec['app']
        proof=read_json(FROZEN/'baseline'/case/'qualification.json')
        checks[case+'_real_baseline_failure']=not proof['passed'] and proof['source_unchanged'] and proof['loaded_source_matches'] and 'harness_error' not in proof and all(proof['actual']['controls'].values())
        known='[big.js] Division by zero' if spec['app']=='calculator-react' else 'closePipWindow is not defined'
        checks[case+'_only_declared_exception']=bool(proof['errors']) and set(proof['errors'])=={known}
        checks[case+'_loaded_source_bytes']=all(proof['loaded_hashes'].get(name)==digest((source/name).read_bytes()) for name in FILES[spec['app']])
        origin=ROOT/('out/stage6-sources-20261011/screening/calculator-react' if spec['app']=='calculator-react' else 'out/stage6-stopwatch-retry-20261011')
        records=read_json(origin/'source-provenance.json')
        checks[case+'_git_blobs']=all((lambda data:hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==record['git_blob'] and digest(data)==record['sha256'])((source/record['path']).read_bytes()) for record in records)
        verified+=len(records)
        human=ROOT/'out/stage6-human-positive-v1-20261011'/case
        healthy=read_json(human/'regression/qualification.json');patch=read_json(human/'reference.patch.json')
        expected=tree_hashes(source);expected.update({file['path']:file['after_sha256'] for file in patch['files']})
        checks[case+'_reference_passes']=healthy['passed'] and healthy['source_unchanged'] and healthy['loaded_source_matches'] and not healthy['errors'] and all(healthy['actual']['controls'].values())
        checks[case+'_reference_only_declared_patch']=tree_hashes(human/'source',{'.haprepair-backups'})==expected
        prompts={mode:read_json(FROZEN/state['prompts'][case][mode]['path']) for mode in MODES}
        checks[case+'_same_common_prompt']=common_contract(prompts)
        checks[case+'_prompt_hashes']=all(digest((FROZEN/state['prompts'][case][mode]['path']).read_bytes())==state['prompts'][case][mode]['sha256'] for mode in MODES)
        checks[case+'_full_pristine_source_in_prompts']=all(
            json.loads(prompt['messages'][1]['content'])['files']=={name:(source/name).read_bytes().decode('utf-8') for name in FILES[spec['app']]} for prompt in prompts.values())
        checks[case+'_no_reference_in_prompt']=all('stage6-human-positive' not in json.dumps(prompt) and 'reference.patch.json' not in json.dumps(prompt) for prompt in prompts.values())
        damaged=copy.deepcopy(prompts)
        payload=json.loads(damaged['source-and-evidence']['messages'][1]['content'])
        payload['files'][next(iter(payload['files']))]+='\nTAMPER'
        damaged['source-and-evidence']['messages'][1]['content']=json.dumps(payload)
        checks[case+'_negative_prompt_mutation_rejected']=not common_contract(damaged)
        sizes[case]={mode:state['prompts'][case][mode]['message_utf8_bytes'] for mode in MODES}
    checks['zero_model_request_records']=not any(path.name=='model-request.json' for folder in ROOT.glob('out/stage6-*') if folder.is_dir() for path in folder.rglob('model-request.json'))
    result={'at':timestamp(),'passed':all(checks.values()),'checks':checks,'upstream_text_files_verified':verified,
        'case_count':len(SPECS),'prompt_count':len(SPECS)*len(MODES),'sizes_utf8_bytes_not_tokens':sizes,
        'generation_requests':0,'formal_execution_allowed':False,
        'scope':'Saved Web qualification and conditional preregistration; no new model/native results.'}
    write_json(ROOT/'out/stage6-preparation-20261011/audit.json',result)
    print(json.dumps({'passed':result['passed'],'checks':len(checks),'upstream_files':verified,'cases':len(SPECS),
        'prompts':6,'failed':[key for key,value in checks.items() if not value],'generation_requests':0}))
    assert result['passed']


if __name__=='__main__':audit()
