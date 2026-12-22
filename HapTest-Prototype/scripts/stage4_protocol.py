"""Independent-application pilot: common contract, different information only."""
import copy
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from haprepair.diagnosis import diagnose
from haprepair.repair import build_prompt

MODES=('source-only','source-and-evidence','source-and-diagnosis')
SPECS=[
    {'id':'todo-bulk-keyboard','app':'todomvc-es5','split':'development'},
    {'id':'todo-clear-toggle','app':'todomvc-es5','split':'development'},
    {'id':'expense-date','app':'expense-tracker','split':'application-holdout'},
    {'id':'expense-responsive','app':'expense-tracker','split':'application-holdout'}]
FILES={
    'todomvc-es5':['index.html','app.js','helpers.js','store.js','model.js','template.js','view.js','controller.js'],
    'expense-tracker':['index.html','script.js','style.css']}
REQUIREMENTS={
    'todo-bulk-keyboard':'Tab from the new-task field must focus the native master checkbox. Space must complete all tasks, and a second Space must reactivate them. Pointer label and individual checkbox controls and active/completed filters must remain functional. Preserve Enter creation, text, and the documented in-memory storage design.',
    'todo-clear-toggle':'After completing all tasks then Clear completed, the master checkbox must be unchecked, with no tasks and main/footer hidden. With mixed active/completed tasks, clear only completed tasks. A following new task must be active and visible. Preserve the documented in-memory storage design. The unchecked empty-state requirement comes from upstream app-spec.md; its visible impact is limited.',
    'expense-date':'Display each calendar date exactly as selected, stored and retained on reload, for 2026-01-15 and leap day 2024-02-29 in Pacific/Honolulu, UTC and Asia/Kuala_Lumpur. Existing en-IN day/month/year display, category filter, totals, genuine chart, literal description text, deletion cancel/confirm and native nonnegative form validation must remain functional. No whole-page layout repair is required in this date-only case.',
    'expense-responsive':'At widths 320, 376 and 768 CSS pixels, empty and populated pages must fit without whole-document horizontal overflow. The existing table may scroll horizontally inside its bounded wrapper; all column headers, original row text, amounts, genuine chart and reachable Delete control must remain. Preserve add/reload/filter/total and delete cancel/confirm. Do not hide overflow at the document or delete required content.'}


def case_passed(case,data):
    if case=='todo-bulk-keyboard':
        return all(data.get(k) is True for k in ('keyboard_completed','keyboard_reverted','pointer_control','individual_control'))
    if case=='todo-clear-toggle':
        return all(data.get(k) is True for k in ('empty','master_unchecked','main_hidden','controls_ok'))
    if case=='expense-date':
        return (data.get('selected_date')=='2026-01-15' and data.get('stored_date')=='2026-01-15' and
                data.get('displayed_date')==data.get('expected_date')=='15 Jan 2026' and
                data.get('leap_date_correct') is True and data.get('controls_ok') is True)
    if case=='expense-responsive':
        return (data['outer_width']<=data['viewport_width'] and data.get('controls_ok') is True
                and data.get('cardsFit') is True and data.get('documentUnclipped') is True)
    raise ValueError('Unknown stage-four case')


def conditions(source,names,report):
    common=build_prompt(source,names,report,'source-only',match_policy='crlf-lf')
    common['messages'][0]['content']+=' All supplied source files are editable. Preserve the stated healthy controls. Read-only upstream helper/style/vendor assets stay unchanged.'
    payload=json.loads(common['messages'][1]['content'])
    raw={'scenario':report['scenario'],'targets':{}}
    for name,target in report['targets'].items():
        raw['targets'][name]={'viewport':target['analysis']['viewport'],
            'checks':[{k:v for k,v in c.items() if k!='runtime_trace'} for c in target['checks']],
            'issues':[{k:v for k,v in i.items() if k in ('kind','node','text','rect','observation')} for i in target['analysis']['issues']]}
    cards=diagnose(report,source)
    for finding in cards['findings']:
        # ponytail: deterministic 7000-byte card budget; full editable files remain common to every mode.
        candidates=[];used=0
        for candidate in finding['source_candidates']:
            size=len(json.dumps(candidate).encode())
            if candidate['path'] in names and used+size<=7000:
                candidates.append(candidate);used+=size
        finding['source_candidates']=candidates
    if not cards['findings'] or any(not f['source_candidates'] for f in cards['findings']):
        raise ValueError('Every diagnosis finding needs unchanged-source grounded candidates; no fallback')
    result={}
    for mode in MODES:
        prompt=copy.deepcopy(common);data=copy.deepcopy(payload)
        if mode=='source-and-evidence':data['runtime_evidence']=raw
        elif mode=='source-and-diagnosis':data['diagnosis']=cards
        prompt['condition']=mode
        # The provider sees source-only in every condition, so all three use the same output schema.
        prompt['messages'][1]['content']=json.dumps(data,ensure_ascii=False)
        result[mode]=prompt
    return result
