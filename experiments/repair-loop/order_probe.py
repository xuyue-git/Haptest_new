"""Device-only probe described in 顺序诊断方案.md. python order_probe.py run | cold | summary. No model call."""
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'scripts'), str(HERE)]
import layout_repair_run as tool
from list_order import titles

CYCLES, COLD = 20, sys.argv[1] == 'cold'
ORDER = {'phone': (2, 0), 'tablet': (0, 2)} if COLD else {'phone': (0, 2), 'tablet': (2, 0)}
FOLDER = HERE/('formal1-order-probe-cold' if COLD else 'formal1-order-probe')


def restart(runner, bundle):
    """The same stop and start that the functional test uses around a database snapshot."""
    assert 'force stop process successfully' in runner.command('shell', 'aa', 'force-stop', bundle).lower()
    for _ in range(24):
        if not runner.command('shell', 'pidof', bundle).strip():
            break
        time.sleep(.25)
    else:
        raise RuntimeError('the application did not stop')
    runner.start()
    return runner.wait('main-before-cold-open', runner.main_ready)


def probe(runner, bundle):
    """Three notes, then open the lowest card and go back, again and again."""
    runner.task, rows = 'list-order-probe', []
    try:
        runner.setup()
        for fixture in ('A', 'B', 'H'):
            runner.create(fixture)
        main = runner.wait('main-ready', runner.main_ready)
        for cycle in range(CYCLES):
            if COLD:
                main = restart(runner, bundle)
            before = titles(runner.output/Path(main['evidence']).with_name('native.json'))
            note = before[-1]
            runner.open_note(note)
            back = runner.button('← 返回')
            main = runner.wait('main-after-reopen', runner.main_ready)
            seen = [titles(runner.output/Path(e['evidence']).with_name('native.json')) for e in (back, main)]
            rows.append(dict(cycle=cycle+1, note=note, before=before, afterBack=seen[0], later=seen[1], stillOld=[bool(s) and s[0] != note for s in seen]))
            runner.result['probe'] = rows
        runner.result['verdict'] = 'captured'
    except Exception as error:
        runner.result.update(verdict='error', harness_error=str(error), traceback=traceback.format_exc())
    finally:
        runner.persist()
    return runner.result


def run():
    FOLDER.mkdir(exist_ok=True)
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    joplin = tool.Joplin(HERE/'formal1')
    for role, numbers in ORDER.items():
        for boot in range(1, 4):
            left = [n for n in numbers if not any(json.loads(p.read_text(encoding='utf-8'))['verdict'] == 'captured' for p in FOLDER.glob(f'{role}-r{n}-*/report.json'))]
            if not left:
                break
            guest_folder = FOLDER/f'device-{role}-{boot}'
            if guest_folder.exists():
                continue
            joplin.ready()
            print(time.strftime('%H:%M:%S'), role, 'boot', boot, left, flush=True)
            try:
                hook, device = joplin.devices.boot(role, guest_folder, tool.read(HERE/f'formal1/package-{left[0]}.json')['application'])
                with hook, joplin.devices.device_lease(), device as guest:
                    for number in left:
                        record = HERE/f'formal1/package-{number}.json'
                        package = tool.read(record)
                        bundle = package['application']['bundle']
                        result = probe(joplin.runner(role, package, guest['target'], FOLDER/f'{role}-r{number}-{boot}', record), bundle)
                        subprocess.run([joplin.hdc, '-t', guest['target'], 'uninstall', bundle], capture_output=True, timeout=60)
                        rows = result.get('probe', [])
                        print(time.strftime('%H:%M:%S'), role, f'r{number}', result['verdict'], len(rows), 'old order', [r['cycle'] for r in rows if any(r['stillOld'])], result.get('harness_error', ''), flush=True)
            except (Exception, SystemExit) as error:
                print(time.strftime('%H:%M:%S'), role, type(error).__name__, str(error)[:300], flush=True)


def summary():
    table = []
    for path in sorted(HERE.glob('formal1-order-probe*/*-r*/report.json')):
        report = json.loads(path.read_text(encoding='utf-8'))
        rows = report.get('probe', [])
        table.append(dict(restartedBeforeEachReturn=path.parents[1].name.endswith('cold'), run=path.parent.name, verdict=report['verdict'], hap=report['hap_sha256'], returns=len(rows), oldRightAfter=sum(r['stillOld'][0] for r in rows),
                          oldLater=sum(r['stillOld'][1] for r in rows), cycles=[r['cycle'] for r in rows if any(r['stillOld'])]))
    (HERE/'formal1-order-probe.json').write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(table, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    {'run': run, 'cold': run, 'summary': summary}[sys.argv[1]]()
