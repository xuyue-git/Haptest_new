"""Separate native human controls; reuse frozen stage-four business contracts."""
import argparse
from pathlib import Path
import shutil
import sys
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts')]
from haprepair.evidence import read_json,write_json,timestamp
from haprepair.repair import digest
from stage4_business import serve
from stage4_protocol import SPECS


def main(output: Path, platform: str, case: str | None = None, *, native_dialogs: bool = False) -> None:
    output=output.resolve()
    if not output.is_relative_to(ROOT/'out') or output.exists():
        raise ValueError('Fresh output inside research out required')
    output.mkdir(parents=True)
    original=ROOT/'scripts/stage4_native_qualify.py'
    text=original.read_text(encoding='utf-8')
    changes={"else '127.0.0.1:5555'":"else '127.0.0.1:15555'",
             "capture_haptest('http://127.0.0.1:7793',":"capture_haptest('http://127.0.0.1:7794',",
             "                    if case:\n                        timezone=None":
             "                    full_viewport=initialize_native_viewport(page,folder,platform,command,bundle,target)\n                    if case:\n                        timezone=None",
             "                    if platform=='android':\n                        command('shell','uiautomator',":
             "                    settle_native_focus(page,full_viewport,folder)\n                    if platform=='android':\n                        command('shell','uiautomator',",
             "                    ev=page.evaluate(":
             "                    verify_frame_ready(page,frame)\n                    ev=page.evaluate(",
             "                    errors=[];received={}":
             "                    errors=[];received={};response_body_errors=[]",
             "                            response=request.response();received[name]=digest(response.body())":
             "                            response=request.response()\n                            try:received[name]=digest(response.body())\n                            except Exception as error:response_body_errors.append({'url':request.url,'file':name,'error':repr(error)})",
             "'loaded_hashes':received,'loaded_source_matches':loaded,":
             "'loaded_hashes':received,'loaded_source_matches':loaded,'response_body_errors':response_body_errors,"}
    for old,new in changes.items():
        if text.count(old)!=1:raise ValueError('Frozen endpoint literal changed')
        text=text.replace(old,new)
    (output/'qualification-adapter.py').write_text(text,encoding='utf-8')
    write_json(output/'adapter-provenance.json',{
        'original_sha256':digest(original.read_bytes()),'adapter_sha256':digest(text.encode()),
        'changes':changes,'frozen_files_modified':0,'native_dialog_adapter':native_dialogs,
        'native_dialog_adapter_sha256':digest((ROOT/'scripts/stage5_native_dialogs.py').read_bytes()) if native_dialogs else None})
    native={'__name__':'stage5_native_adapter','__file__':str(original)}
    exec(compile(text,str(original),'exec'),native)
    def initialize_native_viewport(page,folder,platform,command,bundle,target):
        from haprepair.devices import select_node,import_android
        from haprepair.evidence import capture_haptest
        page.evaluate('() => {document.activeElement.blur();window.scrollTo(0,0);}')
        if platform=='harmony':
            ev=capture_haptest('http://127.0.0.1:7794',folder/'pre-business-native','pre-business',bundle,target)
            web_type='Web'
        else:
            command('shell','uiautomator','dump','/sdcard/stage5-initial-frame.xml')
            xml=command('shell','cat','/sdcard/stage5-initial-frame.xml')
            (folder/'pre-business-native.xml').write_text(xml,encoding='utf-8')
            ev=import_android(xml,'pre-business',752,1632);web_type='android.webkit.WebView'
        frame=select_node(ev,{'type':web_type,'scope':'outermost'})['rect']
        verify_frame_ready(page,frame)
        return page.evaluate('() => ({width:visualViewport.width,height:visualViewport.height})')
    def settle_native_focus(page,expected,folder):
        query='() => ({width:visualViewport.width,height:visualViewport.height,left:visualViewport.offsetLeft,top:visualViewport.offsetTop,scale:visualViewport.scale,focus:document.activeElement.tagName})'
        before=page.evaluate(query)
        page.evaluate('() => {document.activeElement.blur();window.scrollTo(0,0);}')
        # ponytail: await the full viewport measured before business actions, never rescale stale keyboard geometry.
        try:
            page.wait_for_function('expected => Math.abs(visualViewport.width-expected.width)<=2 && Math.abs(visualViewport.height-expected.height)<=2 && visualViewport.offsetLeft===0 && visualViewport.offsetTop===0 && Math.abs(visualViewport.scale-1)<.01',arg=expected,timeout=5000)
        finally:
            write_json(folder/'capture-readiness.json',{'before':before,'after':page.evaluate(query),'expected':expected,
                'focus_intervention':'Blur and top-of-page scroll after business checks, before native geometry capture','model_requests':0})
    def verify_frame_ready(page,frame):
        page.wait_for_function('frame => Math.abs(frame.height/frame.width*visualViewport.width-visualViewport.height)<=2 && visualViewport.offsetLeft===0 && visualViewport.offsetTop===0 && Math.abs(visualViewport.scale-1)<.01',arg=frame,timeout=5000)
    native['settle_native_focus']=settle_native_focus
    native['verify_frame_ready']=verify_frame_ready
    native['initialize_native_viewport']=initialize_native_viewport
    original_connect=native['connect_cdp']
    def guarded_connect(*args,**kwargs):
        browser=original_connect(*args,**kwargs)
        def guard(route):
            url=route.request.url;parts=urlsplit(url)
            if parts.scheme=='http' and parts.hostname=='127.0.0.1' and parts.port==8080:route.continue_()
            elif url=='https://cdn.jsdelivr.net/npm/chart.js':route.fulfill(
                path=str(ROOT/'out/stage4-vendor-20261008/chart.js'),content_type='application/javascript')
            else:route.abort()
        for context in browser.contexts:context.route('**/*',guard)
        return browser
    native['connect_cdp']=guarded_connect
    import stage4_business as business
    original_controls=business.expense_controls
    state={'started_at':timestamp(),'platform':platform,'author':'human-reference',
           'generation_requests':0,'cases':[],'native_dialog_adapter':native_dialogs,
           'scope':'Real research WebView; CDP keys are not native IME acceptance; current device width only.'}
    try:
        for spec in SPECS:
            if case and spec['id']!=case:continue
            name=spec['id'];folder=output/name;folder.mkdir();source=folder/'served';source.mkdir()
            reference=ROOT/'out'/('stage4-human-layout-positive-v2-20261008' if name=='expense-responsive'
                                  else 'stage4-human-positive-controls-20261008')/name/'source'
            shutil.copytree(reference,source/spec['app'],ignore=shutil.ignore_patterns('.haprepair-backups'))
            if native_dialogs:
                from stage5_native_dialogs import native_expense_controls
                target='emulator-5556' if platform=='android' else '127.0.0.1:15555'
                business.expense_controls=lambda page:native_expense_controls(page,platform,target,folder/'native-dialogs')
            try:
                with serve(source,port=8080):native['main'](folder/'native',source,platform,name)
                proof=read_json(folder/'native/qualification.json')
                row={'case':name,'passed':proof['status']=='qualified','status':proof['status']}
            except Exception as error:
                row={'case':name,'passed':False,'status':'native-driver-or-check-failure-preserved','error':repr(error)}
            state['cases'].append(row);write_json(output/'controls.json',state)
            print(row,flush=True)
    finally:
        business.expense_controls=original_controls
        state.update(completed_at=timestamp(),status='passed' if state['cases'] and all(row['passed'] for row in state['cases']) else 'partial-or-failed-preserved')
        write_json(output/'controls.json',state)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--platform',choices=['android','harmony'],required=True)
    parser.add_argument('--case',choices=[spec['id'] for spec in SPECS])
    parser.add_argument('--native-dialogs',action='store_true')
    args=parser.parse_args();main(args.out,args.platform,args.case,native_dialogs=args.native_dialogs)
