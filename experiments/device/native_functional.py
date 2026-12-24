"""Reuse eight unchanged business tasks in a new, explicitly owned app namespace."""
import sys
sys.dont_write_bytecode = True
import hashlib
import importlib.util
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0,str(ROOT))
from haprepair.pipeline import tree_hashes, IGNORED_SOURCE_NAMES
from haprepair.portal_device import device_lease
from private_phone import PROFILE, TARGET, single_device
from haprepair.evidence import write_json

BUNDLE = 'cn.lancenas.joplinhap.haptest20261124func'
OWNER = HERE/'native-app-owner.json'

def read(path):
    return json.loads(path.read_text(encoding='utf-8'))

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def bundle_list(raw):
    text = raw.strip()
    if text.startswith('ID:'):
        lines = text.splitlines()
        if lines[0] != 'ID: 100:' or len(lines) < 2 or any(not line.startswith('\t') for line in lines[1:]):
            raise ValueError('Expected one actual user-100 bundle inventory')
        data = [line[1:] for line in lines[1:]]
    else:
        if text.startswith('bundles:'):
            text = text[len('bundles:'):].strip()
        data = json.loads(text)
    if not isinstance(data,list) or not data or not all(isinstance(item,str) and re.fullmatch(r'[A-Za-z0-9_.]+',item) for item in data):
        raise ValueError('Actual bundle inventory was not a nonempty string list')
    return set(data)

def ownership(phase,names,record):
    if phase == 'baseline':
        if BUNDLE in names or record is not None:
            raise ValueError('Fresh owned namespace is already present or claimed; preserve it')
    elif phase == 'candidate':
        if (BUNDLE not in names or not isinstance(record,dict) or record.get('bundle') != BUNDLE
                or record.get('target') != TARGET or record.get('createdBy') != 'baseline'
                or record.get('candidatePlanSHA256') != digest(HERE/'candidate-plan.json')):
            raise ValueError('No verified prior ownership of this exact test app; reset refused')
    else:
        raise ValueError('Unknown native phase')

def load_driver():
    spec = importlib.util.spec_from_file_location('owned_historical_tasks',ROOT/'scripts/consistency_harmony_joplin.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    # Explicit adapter configuration, separately frozen in every new report.
    # Historical reports and their original driver bytes are never rewritten.
    module.BUNDLE, module.TARGET = BUNDLE, TARGET
    module.DATABASE_DIR = '/data/app/el2/100/database/'+BUNDLE+'/entry/rdb'
    original = module.frozen_test_hashes
    def hashes():
        values = original()
        for path in (Path(__file__),HERE/'test_native_functional.py',HERE/'private_phone.py',HERE/'actual-bm-output.txt'):
            values[path.relative_to(ROOT).as_posix()] = digest(path)
        for name in ('scripts/consistency_dynamic.py','haprepair/native_scope.py','haprepair/consistency_discovery.py',
                'haprepair/portal_application.py','haprepair/portal_device.py','haprepair/portal_sequential.py',
                'haprepair/portal_three_start.py','haprepair/portal_three.py','haprepair/emulator_diagnostics.py'):
            values[name] = digest(ROOT/name)
        return values
    module.frozen_test_hashes = hashes
    return module

def verify_built(phase):
    plan, built = read(HERE/'candidate-plan.json'), read(HERE/(phase+'-build.json'))
    source, hap = Path(plan[phase]), Path(built['hap'])
    if (built['source_hashes'] != plan[phase+'Hashes'] or tree_hashes(source,IGNORED_SOURCE_NAMES) != built['source_hashes']
            or digest(hap) != built['hap_sha256'] or built['application']['bundle'] != BUNDLE):
        raise ValueError('Actual source/HAP is not the reviewed built input')
    return source,hap

def run_phase(phase, source, hap):
    folder = HERE/('native-'+phase+'-ready')
    if folder.exists():
        raise ValueError('Keep existing native attempt; no overwrite or blind rerun')
    module = load_driver()
    class OwnedRunner(module.HarmonyRunner):
        def command(self,*args):
            if args and args[0] == 'uninstall' and (phase != 'candidate' or args != ('uninstall',BUNDLE)):
                raise ValueError('Only the proven owned candidate namespace can be reset')
            return super().command(*args)

        def setup(self):
            metadata = module.hap_metadata(self.hap)
            if self.command('shell','param','get','const.ohos.apiversion').strip() != '21' or self.command('shell','param','get','const.product.devicetype').strip() != 'phone':
                raise ValueError('Actual device is not the declared API21 phone')
            names = bundle_list(self.command('shell','bm','dump','-a'))
            ownership(phase,names,read(OWNER) if OWNER.exists() else None)
            self.result.update(api_version='21',hap_metadata=metadata,adapter='new-owned-namespace-mate70-api21',
                adaptation={'bundle':BUNDLE,'target':TARGET,'unchangedBusinessTaskIds':list(module.TASK_IDS),
                    'scope':'New phone run only. Not a replay accepted against an old namespace and not a new independent model benchmark.'})
            if phase == 'candidate':
                removed = self.command('uninstall',BUNDLE)
                if not re.search(r'(?i)uninstall.*success|success.*uninstall',removed):
                    raise ValueError('Owned test-app reset was not acknowledged')
            installed = self.command('install',str(self.hap))
            if not re.search(r'(?i)install.*success|success.*install',installed):
                raise ValueError('Installation not acknowledged')
            raw = self.command('shell','bm','dump','-n',BUNDLE)
            observed = json.loads(raw[raw.index('{'):raw.rindex('}')+1])
            def values(value):
                if isinstance(value,dict):
                    return [v for k,v in value.items() if k in ('bundleName','name')] + [r for v in value.values() for r in values(v)]
                if isinstance(value,list):
                    return [r for v in value for r in values(v)]
                return []
            if BUNDLE not in values(observed):
                raise ValueError('Actual installed app identity is not the owned namespace')
            self.result['installed_metadata'] = observed
            self.result['installed_byte_hash'] = dict(status='unverified',sha256=None,reason='Protected installed HAP bytes not read; build hash alone is not installed-byte proof.')
            if phase == 'baseline':
                with OWNER.open('x',encoding='utf-8') as stream:
                    json.dump(dict(bundle=BUNDLE,target=TARGET,createdBy='baseline',candidatePlanSHA256=digest(HERE/'candidate-plan.json'),
                        buildSHA256=digest(HERE/'baseline-build.json'),installedMetadataSHA256=hashlib.sha256(raw.encode()).hexdigest()),stream,indent=2)
            self.start()
            self.result['device_scope']['phone'] = 'actual-native-API21'
            self.persist()
    result = OwnedRunner(source,hap,folder,TARGET,True).run()
    print(json.dumps(dict(phase=phase,verdict=result['verdict'],checks=[dict(id=c['id'],status=c['status']) for c in result['checks']],
        actualActions=len(result['actions']),sourceUnchanged=result['source_unchanged'],testsUnchanged=result['tests_unchanged']),ensure_ascii=True),flush=True)

    return result


def run():
    baseline = verify_built('baseline')
    candidate = verify_built('candidate')
    application = read(HERE / 'baseline-build.json')['application']
    device_folder = HERE / 'device-baseline-ready'
    if OWNER.exists() or any((HERE / name).exists() for name in ('device-baseline-ready','native-baseline-ready','native-candidate-ready')):
        raise ValueError('An attempt is already recorded in this directory')
    with device_lease(), single_device('phone', device_folder, inventory_parser=bundle_list, application=application) as device:
        if device['target'] != TARGET or device['profile'] != PROFILE or device['reused']:
            raise ValueError('Owned device identity mismatch')
        result = run_phase('baseline', *baseline)
        if result['verdict'] not in ('passed','failed') or not result.get('source_unchanged') or not result.get('tests_unchanged'):
            raise RuntimeError('Baseline did not yield a complete comparison. Candidate was not installed.')
        run_phase('candidate', *candidate)


if __name__ == '__main__':
    run()
