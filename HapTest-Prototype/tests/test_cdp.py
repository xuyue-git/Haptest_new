from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import json
import subprocess
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import threading

from haprepair.cdp import select_page, capture_cdp, forwarded_endpoint, select_socket, probe_native_input


class CDPTests(unittest.TestCase):
    def test_socket_discovery_tracks_current_app_pid(self):
        raw='0000: 0000 0000 0000 0001 01 99 @webview_devtools_remote_345\n0000: 0000 0000 0000 0001 01 98 @webview_devtools_remote_777'
        self.assertEqual(select_socket(raw,'345\n'),'webview_devtools_remote_345')
        with self.assertRaises(ValueError): select_socket(raw,'100')
        with self.assertRaises(ValueError): select_socket(raw,'345 777')
    def test_real_chrome_attachment_measures_dom_and_leaves_browser_alive(self):
        chrome=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
        if not chrome.is_file():
            self.skipTest('Integration fixture requires installed Chrome')
        from haprepair.analysis import analyze
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'index.html').write_text('<!doctype html><style>body{margin:0}#wide{width:2000px}#title{width:30px;white-space:nowrap;overflow:hidden}#save,#cover{position:absolute;top:160px;left:20px;width:100px;height:40px}#cover{z-index:2}</style><div id="wide">wide</div><p id="title">Long required text is clipped</p><button id="save">Save</button><div id="cover">Overlay</div>',encoding='utf-8')
            class Handler(SimpleHTTPRequestHandler):
                def __init__(self,*a,**kw): super().__init__(*a,directory=str(root),**kw)
                def log_message(self,*a): pass
            server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            url=f'http://127.0.0.1:{server.server_port}/index.html'
            proc=subprocess.Popen([str(chrome),'--headless=new','--remote-debugging-port=0',
                                   '--user-data-dir='+str(root/'profile'),'--no-first-run','--no-default-browser-check',url],
                                  stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                active=root/'profile/DevToolsActivePort'
                deadline=time.monotonic()+20
                while not active.exists() and time.monotonic()<deadline:
                    time.sleep(.1)
                self.assertTrue(active.exists(),'Chrome did not expose a private CDP endpoint')
                endpoint='http://127.0.0.1:'+active.read_text().splitlines()[0]
                while time.monotonic()<deadline:
                    pages=json.load(urllib.request.urlopen(endpoint+'/json/list',timeout=3))
                    if any(p.get('url')==url for p in pages): break
                    time.sleep(.1)
                ev=capture_cdp(endpoint,url,root/'capture','fixture','stable',source_document='index.html',checks=[
                    {'action':'assert_text','selector':'#save','value':'Save'},
                    {'action':'click','selector':'#title'}])
                self.assertEqual({i['kind'] for i in analyze(ev)['issues']},{'horizontal-overflow','text-clipping','occlusion'})
                wide = next(node for node in ev['nodes'] if node['key'] == 'wide')
                self.assertTrue(any(rule['stylesheet'] == 'index.html' for rule in wide['matched_rules']))
                self.assertTrue(ev['checks'][0]['passed'])
                self.assertEqual(ev['checks'][0]['value'],'Save')
                self.assertFalse(ev['checks'][1]['passed'])
                self.assertIn('Expected assertion',ev['checks'][1]['error'])
                self.assertEqual(ev['validation_scope'],'cdp-endpoint-only')
                self.assertIsNone(proc.poll(),'CDP collector must not close the owning browser')
                pages=json.load(urllib.request.urlopen(endpoint+'/json/list',timeout=3))
                self.assertEqual(len([p for p in pages if p.get('url')==url]),1)
                from playwright.sync_api import sync_playwright
                with sync_playwright() as driver:
                    connected = driver.chromium.connect_over_cdp(endpoint)
                    try:
                        live = select_page([page for context in connected.contexts for page in context.pages], url)
                        from haprepair.cdp import verify_loaded_styles
                        original = live.locator('style').first.text_content()
                        expected = [{'path':None,'inline_index':0,'source':'index.html',
                                     'source_sha256':'fixture','content':original}]
                        self.assertTrue(verify_loaded_styles(live,expected)[0]['passed'])
                        expected[0]['content'] += '\n#unexpected {width:999px}'
                        with self.assertRaisesRegex(RuntimeError,'stale-resource'):
                            verify_loaded_styles(live,expected)
                        live.evaluate("() => {document.querySelector('#cover').remove(); window.businessClicks=0; document.querySelector('#save').onclick=()=>window.businessClicks++;}")
                        observed = live.evaluate(Path(__file__).resolve().parents[1].joinpath('haprepair/probe.js').read_text())
                        frame = {'x':0,'y':0,**observed['viewport']}
                        validated = probe_native_input(live,observed,live.mouse.click,frame)
                        self.assertEqual(validated['status'],'passed')
                        self.assertEqual(live.evaluate('businessClicks'),0,'Probe must not replay business handlers')
                        rejected = probe_native_input(live,observed,lambda x,y:None,frame)
                        self.assertEqual(rejected['status'],'failed')
                        self.assertTrue(live.evaluate("() => !window.__haprepairNativeProbe"))
                        def transient_pressed_style(x,y):
                            live.mouse.click(x,y)
                            live.evaluate("() => {const button=document.querySelector('#save');button.style.transform='scale(.98)';setTimeout(()=>button.style.transform='',200);}")
                        settled = probe_native_input(live,observed,transient_pressed_style,frame)
                        self.assertEqual(settled['status'],'passed','A released control may still be completing its pressed style')
                        def persistent_state_change(x,y):
                            live.mouse.click(x,y)
                            live.evaluate("document.querySelector('#save').textContent='Changed'")
                        changed = probe_native_input(live,observed,persistent_state_change,frame)
                        self.assertEqual(changed['status'],'incomplete','Persistent control changes must not be accepted as a stable measurement')
                        self.assertTrue(live.evaluate("() => !window.__haprepairNativeProbe"))
                        # Browser fixture only: reproduce a mobile layout viewport expanding under overflow.
                        session=live.context.new_cdp_session(live)
                        session.send('Emulation.setDeviceMetricsOverride',{
                            'width':376,'height':743,'deviceScaleFactor':3.5,'mobile':True})
                        live.evaluate("() => {const meta=document.createElement('meta');meta.name='viewport';meta.content='width=device-width,initial-scale=1';document.head.append(meta);}")
                        mobile=live.evaluate(Path(__file__).resolve().parents[1].joinpath('haprepair/probe.js').read_text())
                        self.assertGreater(mobile['layout_viewport']['width'],mobile['viewport']['width'])
                        self.assertEqual(mobile['viewport'],{'width':376,'height':743})
                    finally: connected.close()
            finally:
                if proc.poll() is None:
                    subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],capture_output=True)
                    proc.wait(timeout=10)
                server.shutdown()
                server.server_close()
                thread.join()

    def test_page_selection_requires_unique_exact_url(self):
        class Page:
            def __init__(self,url): self.url=url
        a=Page('http://localhost/app')
        self.assertIs(select_page([a,Page('http://localhost/other')],a.url),a)
        with self.assertRaises(ValueError): select_page([a,Page(a.url)],a.url)
        with self.assertRaises(ValueError): select_page([a],a.url+'/missing')

    def test_remote_cdp_endpoint_rejected_before_connect(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                capture_cdp('https://example.com','http://app',Path(folder)/'capture','meal','fixture')

    def test_forward_cleanup_even_when_capture_fails(self):
        calls=[]
        def run(argv,*args):
            calls.append(argv)
            return b''
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.cdp.run_command',side_effect=run):
            with self.assertRaises(RuntimeError):
                with forwarded_endpoint('android','adb','serial','webview_devtools_remote_123',Path(folder)) as endpoint:
                    self.assertTrue(endpoint.startswith('http://127.0.0.1:'))
                    raise RuntimeError('capture failed')
        self.assertIn('--no-rebind',calls[0])
        self.assertIn('--remove',calls[-1])

    def test_failed_forward_never_attaches(self):
        with tempfile.TemporaryDirectory() as folder, patch('haprepair.cdp.run_command',return_value=b'[Fail] forward failed'):
            with self.assertRaises(RuntimeError):
                with forwarded_endpoint('harmony','hdc','serial','webview_devtools_remote_123',Path(folder)):
                    self.fail('Must not connect after forwarding failure')
