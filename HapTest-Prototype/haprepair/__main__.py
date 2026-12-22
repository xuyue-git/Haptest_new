from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .analysis import analyze, compare
from .evidence import capture_haptest, import_haptest, read_json, write_json
from .repair import apply_patchset, build_prompt, digest, make_patch, request_model, source_path


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description='HapTest evidence, source repair proposals and regression prototype')
    commands = root.add_subparsers(dest='command', required=True)
    imported = commands.add_parser('import-haptest', help='Import viewer / Page / raw dump JSON')
    imported.add_argument('input', type=Path)
    imported.add_argument('--scenario', required=True)
    imported.add_argument('--out', type=Path, required=True)
    captured = commands.add_parser('capture-haptest', help='Read local HapTest ui-viewer API')
    captured.add_argument('--url', default='http://127.0.0.1:7789')
    captured.add_argument('--scenario', required=True)
    captured.add_argument('--bundle')
    captured.add_argument('--target')
    captured.add_argument('--out', type=Path, required=True)
    browser = commands.add_parser('capture-web', help='Collect actual browser DOM metrics and screenshot')
    browser.add_argument('url')
    browser.add_argument('--scenario', required=True)
    browser.add_argument('--width', type=int, default=390)
    browser.add_argument('--height', type=int, default=844)
    browser.add_argument('--steps', type=Path, help='JSON with actions and checks arrays')
    browser.add_argument('--channel', default='chrome')
    browser.add_argument('--out', type=Path, required=True)
    browser.add_argument('--state-token', help='Fixed fixture/state identifier required for strict regression')
    analysis = commands.add_parser('analyze', help='Detect candidates, map source, emit JSON and HTML')
    analysis.add_argument('input', type=Path)
    analysis.add_argument('--source', type=Path)
    analysis.add_argument('--out', type=Path, required=True)
    comparison = commands.add_parser('compare', help='Compare evidence from the same controlled scenario')
    comparison.add_argument('before', type=Path)
    comparison.add_argument('after', type=Path)
    comparison.add_argument('--out', type=Path, required=True)
    comparison.add_argument('--regression', action='store_true', help='Return nonzero on unresolved candidates or missing comparable checks')
    proposal = commands.add_parser('propose', help='Export prompt or explicitly call configured model')
    proposal.add_argument('--source', type=Path, required=True)
    proposal.add_argument('--files', nargs='+', required=True, help='Explicit source allowlist relative to source root')
    proposal.add_argument('--report', type=Path, required=True)
    proposal.add_argument('--mode', choices=['source-only', 'source-and-evidence', 'source-and-diagnosis'], default='source-and-evidence')
    proposal.add_argument('--online', action='store_true', help='Send allowlisted source to configured model API')
    proposal.add_argument('--response', type=Path, help='Import manual model JSON answer instead of online call')
    proposal.add_argument('--out', type=Path, required=True)
    apply = commands.add_parser('apply', help='Explicitly apply reviewed patch; verify hashes and back up originals')
    apply.add_argument('patch', type=Path)
    apply.add_argument('--source', type=Path, required=True)
    example = commands.add_parser('demo', help='Run isolated browser demonstration, including regression')
    example.add_argument('--out', type=Path, default=Path('out/demo'))
    experiment = commands.add_parser('experiment', help='Run a real-model paired experiment in isolated copies')
    experiment.add_argument('--suite', type=Path, default=Path('examples/experiment-suite.json'))
    experiment.add_argument('--out', type=Path, required=True)
    health = commands.add_parser('doctor', help='Read device availability; never claim device acceptance')
    health.add_argument('--adb', default='adb')
    health.add_argument('--hdc', default='hdc')
    health.add_argument('--required', choices=['harmony', 'android', 'both'], default='harmony')
    health.add_argument('--out', type=Path, required=True)
    device = commands.add_parser('capture-device', help='Replay a fixed native task and collect evidence')
    device.add_argument('config', type=Path)
    device.add_argument('--scenario', required=True)
    device.add_argument('--state-token', required=True)
    device.add_argument('--out', type=Path, required=True)
    attached = commands.add_parser('capture-cdp', help='Attach to one existing live debug page; no emulated viewport')
    attached.add_argument('--endpoint', required=True)
    attached.add_argument('--page-url', required=True)
    attached.add_argument('--scenario', required=True)
    attached.add_argument('--state-token', required=True)
    attached.add_argument('--steps', type=Path)
    attached.add_argument('--out', type=Path, required=True)
    cross = commands.add_parser('compare-platforms', help='Compare explicitly mapped business controls')
    cross.add_argument('left', type=Path)
    cross.add_argument('right', type=Path)
    cross.add_argument('--mapping', type=Path, required=True)
    cross.add_argument('--out', type=Path, required=True)
    baseline = commands.add_parser('pipeline-prepare', help='Build/install/setup/capture isolated baseline; export model prompt')
    baseline.add_argument('manifest', type=Path)
    baseline.add_argument('--out', type=Path, required=True)
    retest = commands.add_parser('pipeline-verify', help='Apply reviewed patch in a copy, build/install/retest')
    retest.add_argument('baseline', type=Path)
    retest.add_argument('--patch', type=Path, required=True)
    retest.add_argument('--reviewed-sha256', required=True)
    retest.add_argument('--out', type=Path, required=True)
    automatic = commands.add_parser('auto-repair', help='Capture, model-generate, patch and retest without manual edits')
    automatic.add_argument('manifest', type=Path)
    automatic.add_argument('--out', type=Path, required=True)
    automatic.add_argument('--mode', choices=['source-and-evidence', 'source-and-diagnosis'], default='source-and-diagnosis')
    automatic.add_argument('--attempts', type=int, default=2)
    automatic.add_argument('--write-back', action='store_true', help='Write passing patch into original source with backup')
    return root


def main() -> int:
    args = parser().parse_args()
    if args.command == 'import-haptest':
        write_json(args.out, import_haptest(read_json(args.input), args.scenario))
        print(args.out)
    elif args.command == 'capture-haptest':
        capture_haptest(args.url, args.out, args.scenario, args.bundle, args.target)
        print(args.out / 'evidence.json')
    elif args.command == 'capture-web':
        from .browser import capture_web
        steps = read_json(args.steps) if args.steps else {}
        evidence = capture_web(args.url, args.out, args.scenario, args.width, args.height, steps.get('actions'), steps.get('checks'), args.channel)
        if args.state_token:
            evidence['state_token'] = args.state_token
            write_json(args.out / 'evidence.json', evidence)
        print(args.out / 'evidence.json')
    elif args.command == 'analyze':
        from .report import write_report
        evidence = read_json(args.input)
        report = analyze(evidence, args.source)
        write_json(args.out / 'analysis.json', report)
        screenshot = args.input.parent / evidence.get('screenshot', 'screenshot.png')
        # Evidence files cannot ask the report to embed an arbitrary local file.
        if not screenshot.resolve().is_relative_to(args.input.parent.resolve()):
            raise ValueError('Screenshot path escapes evidence directory')
        result = write_report(args.out, [dict(label=evidence['scenario'], evidence=evidence, analysis=report, screenshot=screenshot)])
        print(result)
    elif args.command == 'compare':
        before, after = read_json(args.before), read_json(args.after)
        if args.regression:
            from .pipeline import regression_status
            result = regression_status(before, after)
        else:
            result = compare(before, after)
        write_json(args.out, result)
        print(args.out)
        if args.regression:
            return 0 if result['status'] == 'passed' else 1
    elif args.command == 'propose':
        if args.online and args.response:
            raise ValueError('Choose --online or --response, not both')
        if any((args.out / name).exists() for name in ('candidate.patch.json', 'candidate.diff', 'model-result.json')):
            raise ValueError('Proposal output already contains results; choose a new directory to preserve evidence')
        report = read_json(args.report)
        prompt = build_prompt(args.source, args.files, report, args.mode)
        write_json(args.out / 'prompt.json', prompt)
        if not args.online and not args.response:
            print(args.out / 'prompt.json')
            return 0
        response = request_model(prompt) if args.online else {'answer': read_json(args.response), 'model': 'manual-response', 'usage': None}
        write_json(args.out / 'model-result.json', response)
        answer = response['answer']
        if args.mode == 'source-and-diagnosis':
            from .diagnosis import validate_inspection
            import json
            validate_inspection(answer, json.loads(prompt['messages'][1]['content'])['diagnosis'])
        if not answer.get('edits'):
            print('No patch proposed; see model-result.json')
            return 2
        for edit in answer['edits']:
            if edit['path'] not in args.files:
                raise ValueError('Model tried to edit a file outside explicit allowlist')
        for name, expected in prompt['source_hashes'].items():
            if digest(source_path(args.source, name).read_bytes()) != expected:
                raise ValueError('Source changed while waiting for model')
        patch = make_patch(args.source, answer['edits'], f"model:{response['model']}; mode:{args.mode}; unverified",
                           source_ranges=prompt.get('source_ranges'))
        write_json(args.out / 'candidate.patch.json', patch)
        (args.out / 'candidate.diff').write_text(patch['diff'], encoding='utf-8')
        print(args.out / 'candidate.diff')
    elif args.command == 'apply':
        apply_patchset(args.source, read_json(args.patch))
        print('Patch applied; originals backed up. Run capture and compare --regression next.')
    elif args.command == 'demo':
        from .demo import demo
        print(demo(args.out))
    elif args.command == 'experiment':
        from .experiment import experiment
        experiment(args.suite, args.out.resolve())
        print(args.out / 'report.html')
    elif args.command == 'doctor':
        from .devices import doctor
        result = doctor(args.adb, args.hdc, args.required)
        write_json(args.out, result)
        print(args.out)
        return 0 if result['ready'] else 1
    elif args.command == 'capture-device':
        from .devices import capture_device
        capture_device(read_json(args.config), args.out, args.scenario, args.state_token)
        print(args.out / 'evidence.json')
    elif args.command == 'capture-cdp':
        from .cdp import capture_cdp
        steps = read_json(args.steps) if args.steps else {}
        capture_cdp(args.endpoint,args.page_url,args.out,args.scenario,args.state_token,steps.get('actions'),steps.get('checks'))
        print(args.out / 'evidence.json')
    elif args.command == 'compare-platforms':
        from .crossplatform import compare_platforms
        result = compare_platforms(read_json(args.left), read_json(args.right), read_json(args.mapping))
        write_json(args.out, result)
        print(args.out)
        return 0 if result['verdict'] == 'no-observed-differences' else 1
    elif args.command == 'pipeline-prepare':
        from .pipeline import prepare
        result = prepare(args.manifest, args.out)
        print(args.out / 'report.html')
        return 0 if result['status'] == 'baseline-collected' else 1
    elif args.command == 'pipeline-verify':
        from .pipeline import verify
        result = verify(args.baseline, args.patch, args.reviewed_sha256, args.out)
        print(args.out / 'report.html')
        return 0 if result['status'] == 'passed' else 1
    elif args.command == 'auto-repair':
        from .pipeline import auto_repair
        result = auto_repair(args.manifest, args.out, mode=args.mode,
                             attempts=args.attempts, write_back=args.write_back)
        print(args.out / 'report.html')
        return 0 if result['status'] in ('repaired','no-observed-issue') else 1
    return 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f'{type(error).__name__}: {error}', file=sys.stderr)
        raise SystemExit(2)
