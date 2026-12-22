"""Generic Stage repair with original evidence, source and replay-plan bindings."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from .pipeline import copy_source, tree_hashes, IGNORED_SOURCE_NAMES
from .repair import make_patch, apply_patchset, build_prompt
from .portal_model import _patch
from .portal_consistency import validate_complete_report, artifact
from .portal_application import inspect_project, build_command, select_hap, read_hap
from .portal_three import write_build_baseline, ROLES
from .evidence import write_json
from . import visual_consistency
ROOT = Path(__file__).resolve().parents[1]
IGNORED = IGNORED_SOURCE_NAMES | {'.haprepair-backups'}

def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def hashes(source):
    return tree_hashes(Path(source), IGNORED)

def _guards(output):
    h = read(output / 'model-handoff.json')
    before = read(output / 'baseline.json')
    if read(h['baseline_report']) != before:
        raise ValueError('Baseline snapshot differs from original report')
    selected = h.get('visual_selection')
    validate_complete_report(before, Path(h['baseline_report']).parent, 0 if before.get('verdict') == 'passed' else 1)
    if selected:
        visual_consistency.validate_selection(selected, h['baseline_report'])
    elif before.get('verdict') != 'failed':
        raise ValueError('Expected a failed baseline')
    if h.get('original_source_hashes') != before['source_hashes'] or not h.get('source_hashes') or any((before['source_hashes'].get(name) != value for name, value in h['source_hashes'].items())):
        raise ValueError('Editable source hashes differ from original report')
    app = inspect_project(Path(before['source']))
    if any((not name.startswith(app['moduleDir'] + '/src/main/') or '/resources/' in name or Path(name).suffix.lower() not in ('.ets', '.ts', '.css', '.json') for name in h['source_hashes'])):
        raise ValueError('Invalid editable source selection')
    if sha(h['baseline_report']) != h['baseline_report_sha256'] or sha(h['plan_path']) != h['plan_file_sha256'] or hashes(before['source']) != before['source_hashes']:
        raise ValueError('Original source, report or frozen plan changed')
    if Path(h['candidate']).resolve() == Path(before['source']).resolve():
        raise ValueError('Candidate cannot be original source')
    return (h, before)

def prepare(report_path, output, candidate, include_images=False, *, visual_selection=None, source_ranges=None):
    report_path = Path(report_path).resolve()
    output = Path(output).resolve()
    candidate = Path(candidate).resolve()
    before = read(report_path)
    validate_complete_report(before, report_path.parent, 0 if before.get('verdict') == 'passed' else 1)
    if visual_selection:
        visual_consistency.validate_selection(visual_selection, report_path)
    elif before['verdict'] != 'failed':
        raise ValueError('Only completed comparable application failures are repairable')
    if candidate.exists() or output.exists() or candidate.is_relative_to(Path(before['source']).resolve()) or output.is_relative_to(Path(before['source']).resolve()) or Path(before['source']).resolve().is_relative_to(candidate) or Path(before['source']).resolve().is_relative_to(output) or output.is_relative_to(candidate):
        raise ValueError('Use fresh isolated candidate and output directories')
    source = Path(before['source'])
    application = inspect_project(source)
    names = sorted((name for name in before['source_hashes'] if name.startswith(application['moduleDir'] + '/src/main/') and Path(name).suffix.lower() in ('.ets', '.ts', '.css', '.json') and ('/resources/' not in name)))
    if source_ranges is not None:
        if not isinstance(source_ranges, dict) or not source_ranges or not set(source_ranges).issubset(names):
            raise ValueError('Repair source ranges must select known editable source files')
        names = sorted(source_ranges)
    if not names:
        raise ValueError('No editable Stage source files found')
    prompt = build_prompt(source, names, {'checks': before['checks'], 'checkpoints': before['checkpoints'], 'coverage': before['coverage'], 'requirements': {'scope': 'Repair only observed common-state differences. Preserve all healthy checks and behavior; unknown/driver failures are not application defects.'}}, 'source-and-evidence', source_ranges=source_ranges, source_byte_limit=512000)
    payload = json.loads(prompt['messages'][-1]['content'])
    payload['task'] = 'Repair actual THREE-DEVICE SEMANTIC CONSISTENCY differences across phone, tablet and 2in1 at the same observed checkpoints. Preserve healthy behavior and all required content. Never repair unknown observations or driver failures; abstain when source evidence is insufficient.'
    payload['collection'] = dict(mode=before.get('execution_mode','parallel'),
        scope='Evidence may be sequential, with different capture times and preserved guest data. Do not infer real-time synchronization or repair uncertain account/data/time differences.')
    if visual_selection:
        payload['human_confirmed_visual'] = visual_selection
        payload['task'] += ' Also repair only the explicitly human-confirmed visual candidates. Keep the original semantic verdict unchanged. Candidate boxes are raw image coordinates, not proven root causes.'
    if include_images:
        payload['screenshot_scope'] = 'Original raw PNGs are preserved, ordered phone, tablet, 2in1. The local adapter supplies lossless upright flipY derivatives. Human-confirmed boxes remain in RAW normalized coordinates: model_y=1-(raw_y+raw_h). Do not diagnose rotation from capture orientation. Limited context, not comprehensive visual acceptance. Large-source batches use text evidence and confirmed candidates instead of resending images.'
    prompt['messages'][-1]['content'] = json.dumps(payload, ensure_ascii=False)
    if len(json.dumps(prompt['messages'], ensure_ascii=False).encode('utf-8')) > 6000:
        from .source_batches import prepare as prepare_batches
        prompt['source_batches'] = prepare_batches(prompt)
    output.mkdir(parents=True)
    copy_source(source, candidate)
    if hashes(candidate) != before['source_hashes']:
        raise ValueError('Copied source differs from observed baseline')
    shutil.copyfile(report_path.parent / 'plan.json', output / 'plan.json')
    prompt.update(candidate=str(candidate), baseline_report=str(report_path), baseline_report_sha256=sha(report_path), plan_path=str(output / 'plan.json'), plan_file_sha256=sha(output / 'plan.json'), original_source_hashes=before['source_hashes'])
    if visual_selection:
        prompt['visual_selection'] = visual_selection
    if include_images:
        point = next(p for p in before['checkpoints'] if (p['id'] == visual_selection['checkpoint_id'] if visual_selection else any(c['status'] == 'failed' for c in p['checks'])))
        prompt['images'] = [dict(path=str(artifact(report_path.parent, point['observations'][role]['screenshot'], '.png')), sha256=before['evidence_hashes'][point['observations'][role]['screenshot']], role=role, input_transform='flipY') for role in ROLES]
    write_json(output / 'model-handoff.json', prompt)
    write_json(output / 'baseline.json', before)
    return dict(handoff=str(output / 'model-handoff.json'), candidate=str(candidate), plan=str(output / 'plan.json'))

def apply(output, response_path):
    output = Path(output)
    h, before = _guards(output)
    source = Path(h['candidate'])
    if (output / 'patch.json').exists():
        raise ValueError('Patch attempt already exists')
    if hashes(source) != h['original_source_hashes']:
        raise ValueError('Candidate source changed since model handoff')
    response = _patch(read(response_path), h)
    if not response['edits']:
        raise ValueError('Model abstained: empty edit list is not a repair')
    patch = make_patch(source, response['edits'], 'local-consistency-model', source_ranges=h.get('source_ranges'), match_policy=h.get('replacement_match_policy', 'exact'))
    write_json(output / 'model-response.json', response)
    write_json(output / 'patch.json', patch)
    apply_patchset(source, patch)
    (output / 'patch.diff').write_text(patch['diff'], encoding='utf-8')
    write_json(output / 'patched-source.json', hashes(source))
    return dict(candidate=str(source), patch=str(output / 'patch.diff'))

def build(output):
    output = Path(output)
    if (output / 'build.json').exists():
        raise ValueError('Build attempt already exists')
    h, before = _guards(output)
    source = Path(h['candidate'])
    expected = read(output / 'patched-source.json')
    if hashes(source) != expected:
        raise ValueError('Patched candidate changed')
    application = inspect_project(source)
    original = inspect_project(Path(before['source']))
    if any((application[k] != original[k] for k in ('bundle', 'module', 'ability', 'deviceTypes', 'moduleDir'))):
        raise ValueError('Application declarations changed')
    toolchain = read(ROOT / 'out/harmony-app-qualification-20261018/toolchain.json')
    directory = source / application['moduleDir'] / 'build/default/outputs/default'
    if not directory.resolve().is_relative_to(source.resolve()) or any((p.is_symlink() for p in [directory, *directory.parents] if p.is_relative_to(source))):
        raise ValueError('Unsafe build output directory')
    if list(directory.glob('*-unsigned.hap')):
        raise ValueError('Stale build outputs exist; prepare a fresh candidate')
    command = build_command(toolchain['command'], application)
    with (output / 'build.log').open('w', encoding='utf-8') as log:
        result = subprocess.run(command, cwd=source, env=dict(os.environ, **toolchain['session_environment']), stdout=log, stderr=subprocess.STDOUT, timeout=900)
    _guards(output)
    if result.returncode or 'BUILD SUCCESSFUL' not in (output / 'build.log').read_text(encoding='utf-8', errors='replace') or hashes(source) != expected:
        raise ValueError('Build failed or modified source')
    hap = select_hap(source, application)
    compiled = read_hap(hap)
    if any((compiled[k] != application[k] for k in ('bundle', 'module', 'ability', 'deviceTypes'))) or not set(ROLES).issubset(compiled['deviceTypes']):
        raise ValueError('Compiled identity or device declarations differ')
    baseline = output / 'consistency-build.json'
    write_build_baseline(source, hap, baseline)
    record = dict(source=str(source), hap=str(hap), hap_sha256=sha(hap), source_hashes=expected, baseline=str(baseline), plan=h['plan_path'], plan_path=h['plan_path'], application=application)
    write_json(output / 'build.json', record)
    return record

def accept(output, retest):
    output = Path(output)
    retest = Path(retest).resolve()
    h, before = _guards(output)
    after = read(retest)
    validate_complete_report(after, retest.parent, 0)
    built = read(output / 'build.json')
    patch = read(output / 'patch.json')
    plan = read(h['plan_path'])
    guards = dict(passed=after.get('verdict') == 'passed', same_plan=read(retest.parent / 'plan.json') == plan, same_check_ids=[c['id'] for c in before['checks']] == [c['id'] for c in after['checks']], replay=after.get('plan_mode') == 'replay', source_binding=after.get('source') == built['source'] and after.get('source_hashes') == built['source_hashes'] == hashes(built['source']), hap_binding=after.get('hap_sha256') == built['hap_sha256'] == sha(built['hap']), patch_binding=all((after['source_hashes'].get(f['path']) == f['after_sha256'] for f in patch['files'])))
    if h.get('visual_selection'):
        guards.update(visual_acceptance(output, retest))
    result = dict(accepted=all(guards.values()), guards=guards, baseline_report=h['baseline_report'], retest_report=str(retest), retest_report_sha256=sha(retest), requiresHumanReview=True)
    write_json(output / 'acceptance.json', result)
    return result


def visual_acceptance(output, retest):
    output, retest = Path(output), Path(retest).resolve()
    h, _ = _guards(output)
    confirmation = output/'visual-confirmation.json'
    if not confirmation.is_file():
        return dict(visual_human_review=False)
    record = read(confirmation)
    directory = Path(record['review_directory'])
    result = read(directory/'result.json')
    visual_consistency.validate_saved(result, retest, directory)
    valid = (record['retest_report_sha256'] == sha(retest)
             and record['review_sha256'] == sha(directory/'result.json')
             and record['baseline_selection'] == h['visual_selection']
             and result['checkpoint_id'] == h['visual_selection']['checkpoint_id']
             and not result['findings'] and bool(record.get('confirmedAt')))
    return dict(visual_human_review=valid)


def confirm_visual(output, retest, review_directory):
    """Explicit final human review, after a fresh bound model review of the replay."""
    from .evidence import timestamp
    output, retest, directory = Path(output), Path(retest).resolve(), Path(review_directory).resolve()
    h, _ = _guards(output)
    if not h.get('visual_selection') or str(retest) == h['baseline_report']:
        raise ValueError('需要视觉修复后的独立原计划复测，不能确认原报告')
    pending = accept(output, retest)
    if not all(v for key, v in pending['guards'].items() if key != 'visual_human_review'):
        raise ValueError('原计划语义、源码或构建验收尚未通过')
    result = read(directory/'result.json')
    visual_consistency.validate_saved(result, retest, directory)
    if result['checkpoint_id'] != h['visual_selection']['checkpoint_id'] or result['findings']:
        raise ValueError('新复核检查点不符或仍有待解决视觉候选，不能接受修复')
    write_json(output/'visual-confirmation.json', dict(confirmedAt=timestamp(),
        retest_report_sha256=sha(retest), review_directory=str(directory),
        review_sha256=sha(directory/'result.json'), baseline_selection=h['visual_selection']))
    return accept(output, retest)
