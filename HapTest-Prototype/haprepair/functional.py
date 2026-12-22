"""Runtime code coverage for auditable business-check source candidates."""
from pathlib import Path
import re
from urllib.parse import urlsplit, unquote

from .repair import digest, source_path


def map_coverage(coverage: list, scripts: dict, resources: dict, root: Path) -> list[dict]:
    traces = []
    for item in coverage:
        name = resources.get(unquote(urlsplit(item.get('url', '')).path))
        script = scripts.get(item['scriptId'])
        if not name or not script:
            continue
        path = source_path(root, name)
        raw = path.read_bytes()
        source = raw.decode('utf-8')
        if source.replace('\r\n', '\n').count(script.replace('\r\n', '\n')) != 1:
            continue
        utf16 = script.encode('utf-16-le')
        for function in item.get('functions', []):
            ranges = function.get('ranges', [])
            if not ranges or ranges[0].get('count', 0) <= 0:
                continue
            span = ranges[0]
            start, end = span['startOffset']*2, span['endOffset']*2
            if not 0 <= start < end <= len(utf16):
                continue
            fragment = utf16[start:end].decode('utf-16-le')
            if not fragment.strip() or len(fragment) > 6000:
                continue
            matches = list(re.finditer(r'\r?\n'.join(re.escape(line) for line in fragment.replace('\r\n','\n').split('\n')), source))
            if len(matches) != 1:
                continue
            offset = matches[0].start()
            fragment = matches[0].group()
            traces.append({'path':name, 'line':source.count('\n', 0, offset)+1,
                           'source_sha256':digest(raw), 'source_fragment':fragment,
                           'function':function.get('functionName'), 'count':span['count'],
                           'basis':'CDP precise function coverage; unique script-to-source mapping'})
    # Deterministic source order, not a researcher-authored ranking of suspected causes.
    return sorted(traces, key=lambda trace:(trace['path'], trace['line'], len(trace['source_fragment'])))


class FunctionTrace:
    def __init__(self, page):
        self.session = page.context.new_cdp_session(page)
        self.session.send('Debugger.enable')
        self.session.send('Profiler.enable')
        self.session.send('Profiler.startPreciseCoverage', {'callCount':True, 'detailed':False})

    def finish(self, root: Path, resources: dict) -> dict:
        try:
            coverage = self.session.send('Profiler.takePreciseCoverage')['result']
            scripts = {item['scriptId']:self.session.send('Debugger.getScriptSource', {'scriptId':item['scriptId']})['scriptSource']
                       for item in coverage if unquote(urlsplit(item.get('url', '')).path) in resources}
            return {'coverage':coverage, 'scripts':scripts,
                    'candidates':map_coverage(coverage, scripts, resources, root)}
        finally:
            self.session.send('Profiler.stopPreciseCoverage')
            self.session.detach()
