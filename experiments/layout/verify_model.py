"""Build and test exactly what the model returned. Written before the reply arrived; no request, no hand edit of the reply.

build         isolated copy of the same source with only the model's edits (and its own package name)
run <role>    the same boot, recording and eight frozen tasks as the reference package
judge         the acceptance items of plan.json against the recorded evidence
"""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NATIVE = HERE.with_name('layout-native-20261217')
sys.path[:0] = [str(ROOT), str(ROOT/'scripts'), str(NATIVE)]
VARIANT = 'model'
ROLES = ('phone', 'tablet', '2in1')
TOOLBAR = ['B', 'I', 'S', 'H', '• 列表', '☑ 待办', '<>', '{ }', '🔗', '🖼 图片', '📎 附件']


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def build():
    import build_variants as base
    proposal = read(HERE/'attempt-03/validated-model-proposal.json')
    (file,) = proposal['files']
    base.VARIANTS[VARIANT] = [(e['path'], e['old'].replace('\r\n', '\n'), e['new'].replace('\r\n', '\n')) for e in proposal['edits']]
    base.build(VARIANT)
    assert read(NATIVE/'model-build.json')['sourceHashes'][file['path']] == file['after_sha256']
    print('构建内容与模型回复一致')


def run(role, boot=''):
    """boot: own evidence folder for a further start after the emulator itself failed before the app was installed."""
    import run_fixed
    run_fixed.run(role, [VARIANT], '-model'+boot)



def rerun(role, boot):
    """All eight tasks once more with the same package, only after a harness error and only if no task gave a wrong result. Old evidence is kept."""
    import run_fixed
    from haprepair.portal_device import HDC
    import subprocess
    old = NATIVE/f'native-model-{role}'
    report = read(old/'report.json')
    if report['verdict'] != 'error' or any(c['status'] == 'failed' for c in report['checks']):
        raise SystemExit('上次不是单纯的环境错误，不能重测')
    bundle = read(NATIVE/'model-build.json')['application']['bundle']
    original = run_fixed.base.make_runner

    def fresh(role_, variant, target, window):
        call = lambda *a: subprocess.run([str(HDC), '-t', target, *a], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60).stdout
        if bundle in call('shell', 'bm', 'dump', '-a'):
            print('移除上次安装的测试包', call('uninstall', bundle).strip(), flush=True)
        kept = next(p for p in (NATIVE/f'native-model-{role}-harness-error{i}' for i in range(1, 9)) if not p.exists())
        old.rename(kept)
        return original(role_, variant, target, window)
    run_fixed.base.make_runner = fresh
    run_fixed.run(role, [VARIANT], '-model'+boot)


def judge():
    result = evaluate(read(NATIVE/'model-build.json')['application']['bundle'], {r: f'layout-native-20261217/native-model-{r}' for r in ROLES})
    with (HERE/'native-judgement.json').open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=1)
    print(json.dumps(dict(result, findings={k: len(v) for k, v in result['findings'].items()}), ensure_ascii=False, indent=1))


def control():
    """The judge itself: the tested reference package must be accepted and the unrepaired package must fail on the phone toolbar."""
    from layout_corpus import CORPORA
    results = {}
    for name in ('fixed', 'dual-repair'):
        bundle, *folders = CORPORA[name]
        results[name] = evaluate(bundle, dict(zip(ROLES, folders)))
        print(name, results[name]['accepted'], results[name]['acceptance'], results[name]['undecided'], {k: len(v) for k, v in results[name]['findings'].items()})
    assert results['fixed']['accepted'] and not results['dual-repair']['accepted']
    assert not results['dual-repair']['acceptance']['phoneAllVisible'] and results['dual-repair']['acceptance']['tasks24']


def evaluate(bundle, folders):
    from layout_corpus import aligned
    from haprepair.layout_consistency import compare_layout, inspect_layout
    reports = {r: read(ROOT/'out'/f/'report.json') for r, f in folders.items()}
    assert len({v['hap_sha256'] for v in reports.values()}) == 1
    tasks = {r: {c['id']: c['status'] for c in v['checks']} for r, v in reports.items()}
    editor = {r: dict(pages=0, allVisible=0, oneRow=0, other=[]) for r in ROLES}
    pages, skipped, odd, undecided = 0, [], {}, 0
    for role, folder in folders.items():
        for path in sorted((ROOT/'out'/folder/'observations').glob('*/native.json')):
            try:
                screen = inspect_layout(read(path), bundle)
            except ValueError as error:
                skipped.append([role, path.parent.name, str(error)])
                continue
            found = {s['label']: s for s in screen['subjects'] if s['label'] in TOOLBAR}
            if screen['keyboard'] or not found:
                continue
            row = editor[role]
            row['pages'] += 1
            visible = len(found) == len(TOOLBAR) and all(s['state'] == 'visible' and not s['findings'] for s in found.values())
            row['allVisible'] += visible
            row['oneRow'] += visible and len({s['laid_out'][1] for s in found.values()}) == 1
            if not visible:
                row['other'].append([path.parent.name, {t: found[t]['state'] if t in found else 'absent' for t in TOOLBAR}])
    for label, files in aligned(folders):
        try:
            checks = compare_layout(label, {r: inspect_layout(read(p), bundle) for r, p in files.items()})
        except ValueError:
            continue
        pages += 1
        undecided += sum(c['classification'] == 'insufficient_evidence' for c in checks)
        for c in checks:
            if c['status'] != 'passed' and c['classification'] not in ('covered_by_keyboard', 'insufficient_evidence'):
                odd.setdefault(f"{c['classification']} {c['kind']} {c['label']}", []).append(label)
    result = dict(hapSHA256=reports['phone']['hap_sha256'], tasks=tasks, editor=editor, alignedPages=pages, notInspectable=skipped, undecided=undecided, findings=odd)
    result['acceptance'] = dict(
        phoneAllVisible=editor['phone']['pages'] > 0 and editor['phone']['allVisible'] == editor['phone']['pages'],
        wideAllVisibleOneRow=all(editor[r]['pages'] > 0 and editor[r]['oneRow'] == editor[r]['pages'] for r in ROLES[1:]),
        noNewFinding=not odd, tasks24=all(len(t) == 8 and set(t.values()) == {'passed'} for t in tasks.values()))
    result['accepted'] = all(result['acceptance'].values())
    return result


if __name__ == '__main__':
    if sys.argv[1] in ('run', 'rerun'):
        import steady_timer
        from haprepair.portal_device import EMULATOR
        steady_timer.install(EMULATOR)
    dict(build=build, run=run, rerun=rerun, judge=judge, control=control)[sys.argv[1]](*sys.argv[2:])
