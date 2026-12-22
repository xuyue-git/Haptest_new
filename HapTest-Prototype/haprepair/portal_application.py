"""Bounded, dependency-free discovery for ordinary single-entry Stage projects."""
import ast
import json
import re
import zipfile
from pathlib import Path

_LIMIT = 2 * 1024 * 1024
_ID = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_BUNDLE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$')


def _json5(text):
    # Lex strings before comments: URLs and comment-like text stay intact.
    if len(text) > _LIMIT:
        raise ValueError('Manifest exceeds size limit')
    tokens = []
    i = 0
    while i < len(text):
        c = text[i]
        if c.isspace() or c == '\ufeff': i += 1; continue
        if text.startswith('//', i):
            end = text.find('\n', i); i = len(text) if end < 0 else end + 1; continue
        if text.startswith('/*', i):
            end = text.find('*/', i + 2)
            if end < 0: raise ValueError('Unterminated JSON5 comment')
            i = end + 2; continue
        if c in '\"\'':
            start = i; quote = c; i += 1
            while i < len(text) and text[i] != quote:
                if text[i] == '\\': i += 1
                i += 1
            if i >= len(text): raise ValueError('Unterminated JSON5 string')
            i += 1
            try:
                raw = text[start:i]
                value = json.loads(raw) if quote == '"' else ast.literal_eval(raw)
            except (ValueError, SyntaxError) as exc: raise ValueError('Unsupported JSON5 string') from exc
            tokens.append(('string', value)); continue
        if c in '{}[]:,': tokens.append((c,c)); i += 1; continue
        match = re.match(r'[A-Za-z_$][A-Za-z0-9_$]*|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?', text[i:])
        if not match: raise ValueError('Unsupported JSON5 syntax')
        value = match.group(); tokens.append(('bare',value)); i += len(value)
    pos = 0
    def parse(depth=0):
        nonlocal pos
        if depth > 64 or pos >= len(tokens): raise ValueError('Invalid JSON5 nesting or value')
        kind, value = tokens[pos]; pos += 1
        if kind in ('{','['):
            result = {} if kind == '{' else []
            closing = '}' if kind == '{' else ']'
            while pos < len(tokens) and tokens[pos][0] != closing:
                if kind == '{':
                    key_kind,key = tokens[pos]; pos += 1
                    if key_kind not in ('bare','string') or pos >= len(tokens) or tokens[pos][0] != ':': raise ValueError('Invalid JSON5 object key')
                    pos += 1
                    if key in result: raise ValueError('Duplicate manifest key: '+key)
                    result[key] = parse(depth+1)
                else: result.append(parse(depth+1))
                if pos < len(tokens) and tokens[pos][0] == ',': pos += 1
                elif pos >= len(tokens) or tokens[pos][0] != closing: raise ValueError('Missing JSON5 separator')
            if pos >= len(tokens): raise ValueError('Unclosed JSON5 container')
            pos += 1; return result
        if kind == 'string': return value
        if kind == 'bare':
            try: return json.loads(value)
            except ValueError: pass
        raise ValueError('Unsupported JSON5 value')
    result = parse()
    if pos != len(tokens) or not isinstance(result,dict): raise ValueError('Expected one manifest object')
    return result


def _read(path):
    if not path.is_file() or path.stat().st_size > _LIMIT: raise ValueError('Missing or oversized manifest: '+str(path))
    return _json5(path.read_text(encoding='utf-8-sig'))


def _inside(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()): raise ValueError('Manifest path escapes project')
    return path


def _identity(app, module):
    if not isinstance(app,dict) or not isinstance(module,dict): raise ValueError('Invalid app or module object')
    bundle, name, ability = app.get('bundleName'), module.get('name'), module.get('mainElement')
    if not isinstance(bundle,str) or not _BUNDLE.fullmatch(bundle): raise ValueError('Unsupported or invalid bundleName')
    if not isinstance(name,str) or not _ID.fullmatch(name): raise ValueError('Invalid module name')
    if not isinstance(ability,str) or not _ID.fullmatch(ability): raise ValueError('Missing or invalid mainElement')
    abilities = module.get('abilities',[])
    if not isinstance(abilities,list) or not all(isinstance(a,dict) for a in abilities): raise ValueError('Invalid abilities')
    if len({a.get('name') for a in abilities if isinstance(a.get('name'),str)}) != len(abilities): raise ValueError('Invalid or duplicate ability names')
    if any(not isinstance(a.get('skills',[]),list) for a in abilities): raise ValueError('Invalid ability skills')
    for ability_item in abilities:
        for skill in ability_item.get('skills',[]):
            if not isinstance(skill,dict) or any(not isinstance(skill.get(key,[]),list) or not all(isinstance(v,str) for v in skill.get(key,[])) for key in ('entities','actions')): raise ValueError('Invalid launcher skill')
    launchers = [a for a in abilities if any('entity.system.home' in skill.get('entities',[]) and bool({'action.system.home','ohos.want.action.home'}.intersection(skill.get('actions',[]))) for skill in a.get('skills',[]) if isinstance(skill,dict))]
    if len(launchers) != 1 or launchers[0].get('name') != ability or launchers[0].get('exported') is not True: raise ValueError('Expected unique exported home launcher matching mainElement')
    forms = module.get('deviceTypes')
    if not isinstance(forms,list) or not forms or not all(isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9_]+',x) for x in forms): raise ValueError('Invalid deviceTypes')
    return dict(bundle=bundle,module=name,ability=ability,deviceTypes=forms)


def inspect_project(source: Path) -> dict:
    source = Path(source).resolve()
    app = _read(source/'AppScope/app.json5').get('app',{})
    declared = _read(source/'build-profile.json5').get('modules')
    if not isinstance(declared,list) or not declared: raise ValueError('Missing build-profile modules')
    entries = []
    for item in declared:
        if not isinstance(item,dict) or not isinstance(item.get('srcPath'),str): raise ValueError('Unsupported module srcPath')
        directory = _inside(source,item['srcPath'])
        module = _read(directory/'src/main/module.json5').get('module',{})
        if not isinstance(module,dict): raise ValueError('Invalid Stage module object')
        if module.get('name') != item.get('name'): raise ValueError('Build and manifest module names disagree')
        if module.get('type') == 'entry': entries.append((directory,module))
    if len(entries) != 1: raise ValueError('Expected exactly one Stage entry module')
    directory,module = entries[0]
    result = _identity(app,module)
    resource = module.get('pages')
    if not isinstance(resource,str) or not re.fullmatch(r'\$profile:[A-Za-z_][A-Za-z0-9_]*',resource): raise ValueError('Unsupported pages profile reference')
    pages = _read(directory/'src/main/resources/base/profile'/(resource.split(':')[1]+'.json')).get('src')
    if not isinstance(pages,list) or not pages or not all(isinstance(p,str) and re.fullmatch(r'[A-Za-z0-9_/.-]+',p) and '..' not in p.split('/') and not p.startswith('/') for p in pages): raise ValueError('Invalid pages profile')
    required = ['pages/Index.ets','pages/NoteEditor.ets','pages/NoteSearch.ets','core/services/Repositories.ets']
    result.update(moduleDir=directory.relative_to(source).as_posix(),pages=pages,sourceHints=[],legacySupported=result['bundle']=='cn.lancenas.joplinhap' and directory==source/'entry' and all((directory/'src/main/ets'/p).is_file() for p in required))
    return result


def read_hap(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        manifests = [info for info in archive.infolist() if info.filename.replace('\\','/').split('/')[-1]=='module.json']
        if len(manifests)!=1 or manifests[0].file_size > _LIMIT: raise ValueError('Expected one bounded compiled module.json')
        data = _json5(archive.read(manifests[0]).decode('utf-8-sig'))
    return _identity(data.get('app',{}),data.get('module',{}))


def select_hap(source: Path, application: dict) -> Path:
    directory = _inside(Path(source),application['moduleDir'])/'build/default/outputs/default'
    candidates = sorted(directory.glob('*-unsigned.hap'))
    if len(candidates)!=1: raise ValueError('Expected exactly one freshly built unsigned HAP in '+str(directory))
    if candidates[0].is_symlink(): raise ValueError('HAP output may not be a symlink')
    return candidates[0]


def build_command(template: list, application: dict) -> list:
    module = application['module']
    if not isinstance(module,str) or not _ID.fullmatch(module): raise ValueError('Invalid build module')
    options = [i for i,arg in enumerate(template) if isinstance(arg,str) and 'module=' in arg]
    if len(options)!=1 or not re.fullmatch(r'module=[A-Za-z_][A-Za-z0-9_]*@default',template[options[0]]): raise ValueError('Expected one ordinary module build option')
    result = list(template); result[options[0]] = 'module='+module+'@default'
    return result
