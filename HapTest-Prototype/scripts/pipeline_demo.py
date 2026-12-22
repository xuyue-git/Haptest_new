"""Fixture-only orchestration acceptance. Does not claim model or device success."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from haprepair.evidence import write_json
from haprepair.pipeline import prepare, verify
from haprepair.repair import digest, make_patch

parser = argparse.ArgumentParser()
parser.add_argument('--out', type=Path, required=True)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
output = args.out.resolve()
if output.exists():
    raise SystemExit('Choose a new output directory')
baseline = output/'baseline'
result = prepare(root/'examples/pipeline-web.json', baseline)
if result['status'] != 'baseline-collected':
    raise SystemExit('Baseline failed: ' + str(result.get('error')))
edits = [
    {'path':'style.css','old':'.dashboard { width: 600px; }','new':'.dashboard { width: 100%; }'},
    {'path':'style.css','old':'.meal-name { width: 150px; white-space: nowrap; overflow: hidden; }',
     'new':'.meal-name { width: auto; white-space: normal; overflow: visible; overflow-wrap: anywhere; }'},
    {'path':'style.css','old':'.promo { bottom: 70px; height: 56px; z-index: 10; }',
     'new':'.promo { bottom: 140px; height: 56px; z-index: 10; }'}
]
candidate = make_patch(baseline/'pristine', edits, 'fixture-specific-rule; NOT model output; NOT device test')
patch_file = output/'fixture.patch.json'
write_json(patch_file, candidate)
(output/'fixture.diff').write_text(candidate['diff'], encoding='utf-8')
result = verify(baseline, patch_file, digest(patch_file.read_bytes()), output/'regression')
write_json(output/'summary.json', {'kind':'browser-orchestration-acceptance', 'llm_called':False,
           'device_test':False, 'status':result['status']})
print(output/'regression/report.html')
raise SystemExit(0 if result['status'] == 'passed' else 1)
