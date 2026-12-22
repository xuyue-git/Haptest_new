"""Qualify untouched upstream cases and common-format prompts before any generation."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from stage4_business import run_case
from stage4_protocol import SPECS,FILES,MODES,conditions
from haprepair.evidence import read_json,write_json,timestamp
from haprepair.pipeline import copy_source,tree_hashes
from haprepair.repair import digest


def verify_upstream(source):
    records=read_json(ROOT/'out/stage4-preparation-20261008/source-provenance.json')
    output=[]
    for record in records:
        raw=(source/record['app']/record['local_path']).read_bytes()
        git_blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
        passed=git_blob==record['git_blob'] and digest(raw)==record['sha256']
        output.append(dict(record,verified=passed))
    for name,upstream in (('license.md','license.md'),('learn.json','learn.json')):
        raw=(source/'todomvc-es5'/name).read_bytes()
        tree=read_json(ROOT/'out/stage4-preparation-20261008/tree-tastejs-todomvc.json')
        expected=next(item['sha'] for item in tree['tree'] if item['path']==upstream)
        git_blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
        output.append({'app':'todomvc-es5','local_path':name,'upstream_path':upstream,'git_blob':expected,
            'sha256':digest(raw),'bytes':len(raw),'verified':expected==git_blob})
    if not all(item['verified'] for item in output):raise ValueError('Downloaded file differs from pinned Git blob')
    return output


def main(source,output):
    from playwright.sync_api import sync_playwright
    if output.exists():raise ValueError('Fresh output required')
    output.mkdir(parents=True)
    state={'status':'preparing','started_at':timestamp(),'generation_requests':0,'cases':SPECS,
        'splits_fixed_before_model_outputs':True,'modes':list(MODES),'prompts':{},
        'scope':'Independent static web applications; native qualification pending',
        'limits':['Two application clusters, not four independent samples','TodoMVC ES5 is a teaching example with intentional in-memory storage',
                 'Empty master-checkbox state has limited visible user impact','No causal guarantee from executed-function coverage',
                 'The clear-toggle case contains two interacting faults: wrong render target and unchecked empty-state logic',
                 'The keyboard case controls individual task/filter behavior, not the separately known aggregate-checkbox state defect',
                 '7000-byte source-candidate budget per finding; deterministic source order, not root-cause ranking',
                 'Application holdout means not exposed to this project model pipeline; model pretraining exposure is unknown']}
    write_json(output/'preparation.json',state)
    try:
        state['upstream_provenance']=verify_upstream(source)
        write_json(output/'verified-provenance.json',state['upstream_provenance'])
        for app in sorted({spec['app'] for spec in SPECS}):copy_source(source/app,output/'pristine'/app)
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome',headless=True);state['browser_version']=browser.version
            try:
                for spec in SPECS:
                    app_source=output/'pristine'/spec['app']
                    report,proof=run_case(browser,spec,app_source,output/spec['id']/'baseline')
                    if proof['page_errors'] or not proof['source_unchanged'] or not any(not c['passed'] for c in proof['checks']):
                        raise ValueError('Qualification needs a reproducible failure, unchanged source and no page error: '+spec['id'])
                    if spec['id'].startswith('expense-') and not all(c['actual']['controls_ok'] for c in proof['checks']):
                        raise ValueError('Expense healthy controls failed: '+spec['id'])
                    if spec['id']=='todo-bulk-keyboard' and not all(proof['checks'][0]['actual'][key] for key in ('keyboard_reverted','pointer_control','individual_control')):
                        raise ValueError('Todo keyboard healthy controls failed')
                    if spec['id']=='todo-clear-toggle' and not proof['checks'][0]['actual']['controls_ok']:
                        raise ValueError('Todo clear healthy controls failed')
                    if spec['id']=='expense-date' and not all(c['passed'] for c in proof['checks'][1:]):raise ValueError('Nonnegative timezone controls must pass')
                    if spec['id']=='expense-responsive' and not proof['checks'][-1]['passed']:raise ValueError('Wide healthy control must pass')
                    prompts=conditions(app_source,FILES[spec['app']],report)
                    state['prompts'][spec['id']]={}
                    for mode,prompt in prompts.items():
                        path=output/spec['id']/(mode+'-prompt.json');write_json(path,prompt)
                        state['prompts'][spec['id']][mode]={'path':path.relative_to(output).as_posix(),'sha256':digest(path.read_bytes()),
                            'message_utf8_bytes':sum(len(m['content'].encode()) for m in prompt['messages'])}
                    write_json(output/'preparation.json',state)
            finally:browser.close()
        state.update(status='qualified-web-native-pending',completed_at=timestamp(),source_hashes=tree_hashes(output/'pristine'))
    except Exception as error:
        state.update(status='failed-preserved',error=repr(error));raise
    finally:write_json(output/'preparation.json',state)
    print(json.dumps({'status':state['status'],'cases':len(SPECS),'prompts':state['prompts']},ensure_ascii=True))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True);parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args();main(args.source.resolve(),args.out.resolve())
