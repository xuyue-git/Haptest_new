"""Reframe preserved browser baselines without rerunning or changing old model results."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from haprepair.diagnosis import diagnose
from haprepair.evidence import read_json, write_json
from haprepair.repair import build_prompt

parser=argparse.ArgumentParser()
parser.add_argument('--old-run',type=Path,default=Path('out/real-model-cssom-v2'))
parser.add_argument('--out',type=Path,required=True)
args=parser.parse_args()
if args.out.exists():
    raise SystemExit('Choose a new output directory')
suite=read_json(Path('examples/experiment-cssom-suite.json'))
gold=read_json(Path('examples/localization-gold.json'))['faults']
summary=[]
evaluated=[]
for case in suite['cases']:
    case_dir=args.old_run/case['id']
    source=case_dir/'pristine'
    reports=[read_json(case_dir/f'before-{width}'/'analysis.json') for width,_ in suite['viewports']]
    report={'scenario':case['id'],'viewports':reports}
    card=diagnose(report,source)
    prompt=build_prompt(source,suite['files'],report,'source-and-diagnosis')
    target=args.out/case['id']
    write_json(target/'diagnosis.json',card)
    write_json(target/'prompt.json',prompt)
    summary.append({'case':case['id'],'finding_kinds':[f['kind'] for f in card['findings']],
                    'grounded_candidates':sum(len(f['source_candidates']) for f in card['findings']),
                    'prompt_bytes':len(json.dumps(prompt,ensure_ascii=False).encode('utf-8'))})
    for finding in card['findings']:
        expected=gold[finding['kind']]
        candidates=finding['source_candidates']
        top=candidates[0] if candidates else {}
        evaluated.append({'case':case['id'],'kind':finding['kind'],
                          'top1_matches_injected_rule':top.get('selector')==expected['selector'] and
                          all(top.get('declarations',{}).get(k)==v for k,v in expected['declarations'].items())})
write_json(args.out/'summary.json',{'origin':str(args.old_run),'model_called':False,'cases':summary,
                                   'fixture_localization':{'top1':sum(x['top1_matches_injected_rule'] for x in evaluated),
                                                           'total':len(evaluated),'details':evaluated},
                                   'note':'Reframed previous evidence; not a new model outcome.'})
print(args.out/'summary.json')
