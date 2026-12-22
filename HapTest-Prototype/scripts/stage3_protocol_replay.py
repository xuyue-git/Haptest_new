"""Development-only replay of saved replies; no model calls and no old score edits."""
import argparse
import json
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from stage3_experiment import implementation_hashes
from stage3_business import run_case
from haprepair.diagnosis import validate_inspection
from haprepair.evidence import read_json, timestamp, write_json
from haprepair.pipeline import copy_source, tree_hashes, IGNORED_SOURCE_NAMES
from haprepair.repair import apply_patchset, digest, make_patch


def replay(frozen: Path, answers: Path, output: Path):
    from playwright.sync_api import sync_playwright
    freeze=read_json(frozen/'freeze.json')
    if ((frozen/'superseded.json').exists() or freeze['protocol_revision']!=3 or freeze['implementation_sha256']!=implementation_hashes()
            or freeze['source_hashes']!=tree_hashes(frozen/'pristine',IGNORED_SOURCE_NAMES)):
        raise ValueError('Need an unchanged v3 freeze and pristine source')
    if output.exists():
        raise ValueError('Replay output must be fresh; old scores are never overwritten')
    original=tree_hashes(answers)
    output.mkdir(parents=True)
    state={'status':'running','started_at':timestamp(),'type':'development-protocol-replay',
           'model_generation_requests':0,'old_score_edits':0,'new_model_efficacy_estimate':False,
           'limits':['Saved replies saw older requirements and diagnosis, without the new 20000 control',
                     'Same already-observed application cases; not an independent model experiment'],
           'freeze_sha256':digest((frozen/'freeze.json').read_bytes()),
           'replay_script_sha256':digest(Path(__file__).read_bytes()),'trials':[]}
    write_json(output/'replay.json',state)
    try:
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch(channel='chrome',headless=True)
            try:
                if browser.version!=freeze['browser_version']:
                    raise ValueError('Browser differs from v3 freeze')
                for old in read_json(answers/'experiment.json')['trials']:
                    spec=next(spec for spec in freeze['cases'] if spec['id']==old['case'])
                    folder=output/old['case']/old['mode'];folder.mkdir(parents=True)
                    trial={'case':old['case'],'mode':old['mode'],'old_outcome':old['outcome'],
                           'reply_reference':str(answers/old['relative_dir']/'model-response.json'),
                           'outcome':'no-saved-response'}
                    started=time.monotonic();stage='reply-inspection'
                    reply=Path(trial['reply_reference'])
                    try:
                        if reply.is_file():
                            packet=read_json(reply)
                            answer=json.loads(packet['message']['content'])
                            trial['reply_sha256']=digest(reply.read_bytes())
                            prompt=read_json(answers/old['relative_dir']/'prompt.json')
                            if prompt['source_hashes']!={name:freeze['source_hashes'][name] for name in spec['files']}:
                                raise ValueError('Saved reply source identity differs from v3')
                            if old['mode']=='source-and-diagnosis':
                                validate_inspection(answer,json.loads(prompt['messages'][1]['content'])['diagnosis'],match_policy='crlf-lf')
                            stage='invalid-patch'
                            if any(edit['path'] not in spec['editable'] for edit in answer['edits']):
                                raise ValueError('Edit outside common allowlist')
                            copy_source(frozen/'pristine',folder/'source')
                            candidate=make_patch(folder/'source',answer['edits'],'saved-answer development replay',
                                                 source_ranges=spec['ranges'],match_policy='crlf-lf')
                            write_json(folder/'candidate.patch.json',candidate)
                            apply_patchset(folder/'source',candidate)
                            stage='regression-error'
                            context=browser.new_context(viewport={'width':376,'height':743},timezone_id='Asia/Kuala_Lumpur')
                            try:
                                report,proof=run_case(context.new_page(),spec['id'],folder/'source',folder/'regression')
                            finally:
                                context.close()
                            write_json(folder/'regression/repair-evidence.json',report)
                            expected=dict(freeze['source_hashes'],**{file['path']:file['after_sha256'] for file in candidate['files']})
                            integrity=expected==tree_hashes(folder/'source',IGNORED_SOURCE_NAMES)
                            passed=integrity and not proof['page_errors'] and all(check['passed'] for check in proof['checks'])
                            passed=passed and all(not target['analysis']['issues'] and not target['analysis']['unsupported'] for target in report['targets'].values())
                            trial.update(outcome='pass' if passed else 'regression-failed',source_integrity=integrity,
                                         checks=[{'id':check['id'],'passed':check['passed']} for check in proof['checks']],page_errors=proof['page_errors'])
                    except Exception as error:
                        trial.update(outcome=stage,reason=repr(error))
                    trial['elapsed_seconds']=round(time.monotonic()-started,3)
                    write_json(folder/'trial.json',trial)
                    state['trials'].append(trial);write_json(output/'replay.json',state)
                    print('REPLAY '+trial['case']+' / '+trial['mode']+': '+trial['outcome'],flush=True)
            finally:
                browser.close()
        state.update(status='complete',completed_at=timestamp())
    except Exception as error:
        state.update(status='failed',error=repr(error),completed_at=timestamp())
        raise
    finally:
        state['old_records_unchanged']=original==tree_hashes(answers)
        write_json(output/'replay.json',state)
        if not state['old_records_unchanged']:
            raise ValueError('Old records changed during replay')
    return state


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('frozen','answers','out'):
        parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args()
    replay(args.frozen.resolve(),args.answers.resolve(),args.out.resolve())
