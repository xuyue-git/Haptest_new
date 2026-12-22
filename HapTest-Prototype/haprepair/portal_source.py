"""Read-only Stage qualification and source-only, hash-bound export."""
import hashlib
import json
import re
from pathlib import Path
import zipfile
from .pipeline import tree_hashes, IGNORED_SOURCE_NAMES
from .portal_application import inspect_project, _read


def preflight(source: Path, toolchain: dict | None = None) -> dict:
    source = Path(source)
    issues = []
    def issue(code, path, message, **details):
        issues.append(dict(code=code, severity='error', path=str(path), message=message, **details))
    application = None
    try:
        if source.is_symlink() or bool(getattr(source.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400):
            raise ValueError('源码根目录不能为链接或重解析点')
        tree_hashes(source, IGNORED_SOURCE_NAMES)
        application = inspect_project(source)
    except (ValueError, OSError, TypeError, KeyError) as exc:
        issue('unsupported_source', source, '源码结构不受支持或路径不安全：' + str(exc))
    if toolchain is None:
        path = Path(__file__).resolve().parents[1]/'out/harmony-app-qualification-20261018/toolchain.json'
        try: toolchain = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError): toolchain = {}
    if not isinstance(toolchain, dict): toolchain = {}
    for name in ('node', 'hvigor', 'ohpm', 'java', 'sdk'):
        entry = toolchain.get(name, {})
        if not isinstance(entry, dict) or not entry.get('path') or not Path(entry['path']).exists():
            issue('missing_tool', name, '配置的工具路径不可用')
    sdk = toolchain.get('sdk', {})
    if not isinstance(sdk, dict): sdk = {}
    sdk_root = Path(sdk.get('path', '__missing_sdk__'))
    apis = set()
    if sdk_root.is_dir():
        for path in sdk_root.glob('*/sdk-pkg.json'):
            try: apis.add(int(_read(path)['data']['apiVersion']))
            except (OSError, ValueError, KeyError, TypeError): pass
    if len(apis) != 1:
        issue('sdk_ambiguous', sdk_root, '无法从本地元数据确定唯一的已安装 SDK API')
    if application:
        forms = set(application['deviceTypes'])
        missing = {'phone', 'tablet', '2in1'} - forms
        if missing:
            issue('unsupported_devices', application['moduleDir'],
                  '三设备模式：已声明 ' + '、'.join(sorted(forms)) + '；缺少 ' + '、'.join(sorted(missing)),
                  declaredDeviceTypes=sorted(forms), missingDeviceTypes=sorted(missing))
        try:
            products = _read(source/'build-profile.json5')['app']['products']
            if not products: raise ValueError('缺少构建产品配置')
            if not isinstance(products, list) or not all(isinstance(p, dict) for p in products): raise ValueError('Invalid products')
            for product in products:
                for key in ('compileSdkVersion', 'compatibleSdkVersion', 'targetSdkVersion'):
                    value = declared = product.get(key)
                    if value is None and key != 'compatibleSdkVersion': continue
                    if isinstance(value, str):
                        match = re.fullmatch(r'(?:[0-9]+(?:\.[0-9]+)*\()?([0-9]+)\)?', value)
                        value = int(match.group(1)) if match else None
                    if type(value) is not int:
                        issue('sdk_ambiguous', 'build-profile.json5', f'{key} 必须包含明确的 API 数字或版本括号中的 API 数字')
                    elif apis and (value > max(apis) or value < 1):
                        issue('unsupported_sdk', 'build-profile.json5',
                              f'{key} 声明 {declared!r}（API {value}），本机已安装 API {sorted(apis)}；超出本机能力范围',
                              declaredValue=declared, requiredApi=value, installedApis=sorted(apis))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            issue('sdk_ambiguous', 'build-profile.json5', 'SDK 声明无法确认：' + str(exc))
    dependencies = None
    if application:
        from .source_dependencies import inspect_dependencies
        dependencies = inspect_dependencies(source, application)
        issues.extend(dependencies['issues'])
    return dict(status='blocked' if any(item['severity']=='error' for item in issues) else 'ready', application=application, issues=issues, dependencies=dependencies,
                scope='仅提供本地静态兼容性诊断；不代表构建、依赖、设备或视觉验收通过。')


def export_source(source: Path, destination: Path, expected_hashes: dict) -> dict:
    source, destination = Path(source), Path(destination)
    if source.is_symlink() or bool(getattr(source.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400) or not source.is_dir(): raise ValueError('Unsafe source root')
    if destination.resolve().is_relative_to(source.resolve()): raise ValueError('Export must be outside source')
    hashes = tree_hashes(source, IGNORED_SOURCE_NAMES)
    if hashes != expected_hashes: raise ValueError('Source drift detected')
    excluded, included = [], {}
    private = {'.npmrc', '.ohpmrc', 'captures', 'screenshots', 'recordings', '.ssh', '.aws', '.env', 'local.properties', 'signing-config.json', 'credentials.json', 'secrets.json'}
    for name, sha in hashes.items():
        parts = Path(name).parts
        if name.casefold() == 'source-export-manifest.json' or any(p.lower() in private or p.lower().startswith('.env.') for p in parts) or Path(name).suffix.lower() in {'.pem','.key','.p12','.pfx','.cer','.hap','.app','.zip','.log'}:
            excluded.append(name)
        else: included[name] = sha
    destination.parent.mkdir(parents=True, exist_ok=True)
    exported = {}
    created = False
    try:
        with destination.open('xb') as handle:
            created = True
            with zipfile.ZipFile(handle, 'w', zipfile.ZIP_DEFLATED) as archive:
                for name, sha in included.items():
                    data = (source/name).read_bytes()
                    if hashlib.sha256(data).hexdigest() != sha: raise ValueError('Source changed during export')
                    if Path(name).name.lower() == 'build-profile.json5':
                        from .portal_application import _json5
                        profile = _json5(data.decode('utf-8-sig'))
                        app = profile.get('app', {})
                        if isinstance(app, dict) and app.get('signingConfigs'):
                            app['signingConfigs'] = []
                            data = json.dumps(profile, ensure_ascii=False, indent=2).encode('utf-8')
                    exported[name] = hashlib.sha256(data).hexdigest()
                    archive.writestr(name, data)
                archive.writestr('source-export-manifest.json', json.dumps(dict(files=exported, originalHashes=included, sanitized=[n for n in exported if exported[n] != included[n]], excluded=excluded, scope='Source only; compatibility and acceptance require separate validation'), indent=2))
        if tree_hashes(source, IGNORED_SOURCE_NAMES) != expected_hashes:
            destination.unlink(); raise ValueError('Source changed during export')
    except BaseException:
        if created: destination.unlink(missing_ok=True)
        raise
    return dict(path=str(destination.resolve()), sha256=hashlib.sha256(destination.read_bytes()).hexdigest(), fileCount=len(included), excluded=excluded)
