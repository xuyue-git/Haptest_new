"""Pure fixture validation: never contact devices, models, or running services."""
import copy
import json
import io
import zipfile
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image
from haprepair import portal_consistency as portal
from haprepair.consistency_discovery import freeze_plan, compare_checkpoint
from haprepair.pipeline import tree_hashes, IGNORED_SOURCE_NAMES
from haprepair.evidence import import_haptest
from haprepair.native_scope import scope_application


def replace_fixture_text(report, directory, role, text):
    observation=report['checkpoints'][0]['observations'][role]
    evidence=directory/observation['evidence'];native=evidence.with_name('native.json')
    raw=json.loads(native.read_text(encoding='utf-8'))
    raw['children'][0]['children'][0]['attributes']['text']=text
    observation.update(scope_application(raw,import_haptest(raw,'fixture'),report['application']['bundle']))
    for path,value in ((native,raw),(evidence,observation)):
        path.write_text(json.dumps(value),encoding='utf-8')
        report['evidence_hashes'][path.relative_to(directory).as_posix()]=portal._sha(path)


class DynamicPortalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name); self.directory=self.root/'run/consistency'; self.directory.mkdir(parents=True)
        self.addCleanup(patch.stopall); patch.object(portal,'ROOT',self.root).start()
        self.source=self.root/'source'; self.source.mkdir(); (self.source/'page.ets').write_text('unrelated app')
        self.hap=self.root/'app.hap'
        self.application=dict(bundle='org.example.reader',module='feature',ability='Launcher')
        metadata=dict(name='feature',type='entry',mainElement='Launcher',deviceTypes=list(portal.ROLES),abilities=[dict(name='Launcher',exported=True,skills=[dict(entities=['entity.system.home'],actions=['ohos.want.action.home'])])])
        with zipfile.ZipFile(self.hap,'w') as archive:
            archive.writestr('module.json',json.dumps(dict(app={'bundleName':self.application['bundle']},module=metadata)))

    def fixture(self, count):
        adapters=['scripts/consistency_dynamic.py','haprepair/portal_application.py','haprepair/consistency_discovery.py',
                  'haprepair/native_scope.py']
        frozen=['scripts/consistency_harmony_joplin.py','tests/test_harmony_joplin.py','docs/testing-first-20261018/harmony-business-contract.md','haprepair/devices.py','haprepair/evidence.py','haprepair/pipeline.py','scripts/stage6_native_qualify.py']
        for name in adapters+frozen:
            path=self.root/name; path.parent.mkdir(parents=True,exist_ok=True); path.write_bytes(name.encode())
        hashes=lambda names:{name:portal._sha(self.root/name) for name in names}
        binding=dict(source=str(self.source),source_hashes=tree_hashes(self.source,IGNORED_SOURCE_NAMES),hap_sha256=portal._sha(self.hap),adapter_hashes=hashes(adapters))
        observations={}; devices={}; identities={}; evidence_hashes={}
        image=io.BytesIO();Image.new('RGB',(200,300),'white').save(image,format='PNG');png=image.getvalue()
        for index,role in enumerate(portal.ROLES):
            folder=self.directory/role; folder.mkdir(exist_ok=True)
            target=f'127.0.0.1:{5500+index}'
            raw={'attributes':{'bounds':'[0,0][200,300]'},'children':[{'attributes':{
                'bounds':'[0,0][200,300]','bundleName':self.application['bundle'],'focused':'true','visible':'true'},
                'children':[{'attributes':{'id':f'content-{i}','type':'Text','text':f'实际页面文字{i}',
                    'bounds':'[0,0][100,30]','enabled':'true','visible':'true','clickable':'false'}} for i in range(count)]}]}
            packet=scope_application(raw,import_haptest(raw,'fixture'),self.application['bundle'])
            packet.update(screenshot=f'{role}/native.png',evidence=f'{role}/evidence.json',foreground_verified=True,
                          bundle=self.application['bundle'],target=target,role=role)
            (folder/'native.png').write_bytes(png)
            (folder/'evidence.json').write_text(json.dumps(packet),encoding='utf-8')
            (folder/'native.json').write_text(json.dumps(raw),encoding='utf-8')
            for name in ('native.png','evidence.json','native.json'):
                relative=f'{role}/{name}'; evidence_hashes[relative]=portal._sha(folder/name)
            observations[role]=packet
            devices[role]=dict(target=target,actions=[{'action':'observe'}],screenshots=[packet['screenshot']],final_screenshot=packet['screenshot'])
            identities[role]=dict(target=target,api='21',deviceType=role)
        checks=compare_checkpoint('阅读入口',observations)
        point=dict(id='entry',label='阅读入口',path=[],check_ids=[row['id'] for row in checks])
        plan=freeze_plan(dict(schema=1,bundle=self.application['bundle'],checkpoints=[point],coverage={},**binding))
        (self.directory/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
        (self.directory.parent/'consistency-build.json').write_text(json.dumps(binding),encoding='utf-8')
        return dict(protocol_version='dynamic-native-v1',origin='live-native',application=self.application,finished_at='done',verdict='passed',generation_requests=0,source_unchanged=True,hap_unchanged=True,frozen_tests_unchanged=True,adapter_unchanged=True,hap=str(self.hap),plan_sha256=plan['digest'],frozen_test_hashes=hashes(frozen),evidence_hashes=evidence_hashes,devices=devices,device_identities=identities,checks=checks,checkpoints=[dict(point,observations=observations,checks=copy.deepcopy(checks))],coverage={},**binding)

    def test_variable_dynamic_counts(self):
        for count in (1,3,11):
            portal.validate_complete_report(self.fixture(count),self.directory,0)

    def test_incomplete_or_tampered_evidence_is_error(self):
        report=self.fixture(2)
        for mutate in [lambda r:r.update(checks=[]),lambda r:r['checkpoints'][0]['observations'].pop('tablet'),lambda r:r.update(plan_sha256='fake'),lambda r:r.update(adapter_hashes={}),lambda r:r.update(origin='recorded-native-replay')]:
            altered=copy.deepcopy(report); mutate(altered)
            with self.assertRaises(ValueError): portal.validate_complete_report(altered,self.directory,0)
        (self.directory/'phone/native.png').unlink()
        with self.assertRaises(ValueError): portal.validate_complete_report(report,self.directory,0)

    def test_public_new_mode_does_not_synthesize_old_tasks(self):
        report=self.fixture(3); (self.directory/'report.json').write_text(json.dumps(report))
        public=portal.public_values({'id':'r','output':str(self.directory.parent)})
        self.assertEqual(len(public['checks']),9); self.assertFalse(public['canApprove']); self.assertNotIn('finalContent',public['threeDevices']['phone'])

    def test_execution_error_surfaces_actionable_native_reason_without_approval(self):
        report=self.fixture(1)
        report.update(verdict='error',error='设备初始化未完成：小艺输入法首次提示')
        (self.directory/'report.json').write_text(json.dumps(report),encoding='utf-8')
        values=portal.finish_values({'output':str(self.directory.parent)},2)
        self.assertEqual(values['phase'],'error')
        self.assertIsNone(values['reportSha256'])
        self.assertIn(report['error'],values['stageMessage'])

    def test_forged_rows_and_observations_rejected(self):
        report=self.fixture(2)
        for change in ('actual','status','name'):
            forged=copy.deepcopy(report)
            forged['checks'][0][change]={'phone':'invented'} if change=='actual' else 'invented'
            forged['checkpoints'][0]['checks']=copy.deepcopy(forged['checks'])
            with self.assertRaises(ValueError): portal.validate_complete_report(forged,self.directory,0)
        forged=copy.deepcopy(report)
        forged['checkpoints'][0]['observations']['tablet']['nodes'][0]['text']='Different actual text'
        with self.assertRaises(ValueError): portal.validate_complete_report(forged,self.directory,0)
        observation=forged['checkpoints'][0]['observations']['tablet']
        path=self.directory/observation['evidence']; path.write_text(json.dumps(observation),encoding='utf-8')
        forged['evidence_hashes'][observation['evidence']]=portal._sha(path)
        # The raw observation now differs, but forged all-passed rows still cannot pass.
        with self.assertRaises(ValueError): portal.validate_complete_report(forged,self.directory,0)

    def test_missing_origin_plan_binding_and_bad_png_rejected(self):
        report=self.fixture(1)
        forged=copy.deepcopy(report); forged.pop('origin')
        with self.assertRaises(ValueError): portal.validate_complete_report(forged,self.directory,0)
        forged=copy.deepcopy(report); forged['checkpoints'][0]['path']=[{'kind':'invented'}]
        with self.assertRaises(ValueError): portal.validate_complete_report(forged,self.directory,0)
        image=self.directory/'phone/native.png'; image.write_bytes(b'not a PNG')
        report['evidence_hashes']['phone/native.png']=portal._sha(image)
        with self.assertRaises(ValueError): portal.validate_complete_report(report,self.directory,0)

    def test_rehashed_observation_cannot_hide_raw_content_or_forge_scope_exclusions(self):
        for change in ('omit-content','exclusions'):
            with self.subTest(change=change):
                report=self.fixture(2)
                point=report['checkpoints'][0]
                for observation in point['observations'].values():
                    if change=='omit-content':
                        observation['nodes']=[n for n in observation['nodes'] if n.get('key')!='content-0']
                    else:
                        observation['platform_chrome_exclusions']=[dict(path='root/0/0',rule='arkui-container-modal-v1',kind='default-window-title')]
                    path=self.directory/observation['evidence'];path.write_text(json.dumps(observation),encoding='utf-8')
                    report['evidence_hashes'][observation['evidence']]=portal._sha(path)
                report['checks']=point['checks']=compare_checkpoint(point['label'],point['observations'])
                point['check_ids']=[c['id'] for c in point['checks']]
                plan=json.loads((self.directory/'plan.json').read_text(encoding='utf-8'))
                plan['checkpoints'][0]['check_ids']=point['check_ids']
                plan=freeze_plan(plan)
                (self.directory/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
                report['plan_sha256']=plan['digest']
                with self.assertRaisesRegex(ValueError,'原始层级独立重算'):
                    portal.validate_complete_report(report,self.directory,0)

    def test_frozen_plan_replay_binds_current_build_separately_from_discovery(self):
        report = self.fixture(1)
        plan = json.loads((self.directory/'plan.json').read_text('utf-8'))
        report.update(plan_mode='replay', replay_origin={key:plan[key] for key in ('source_hashes','hap_sha256')})
        (self.source/'page.ets').write_text('repaired source')
        report['source_hashes'] = tree_hashes(self.source, IGNORED_SOURCE_NAMES)
        (self.directory.parent/'consistency-build.json').write_text(json.dumps(
            {key:report[key] for key in ('source','source_hashes','hap_sha256')}),encoding='utf-8')
        portal.validate_complete_report(report,self.directory,0)
        report['plan_mode'] = 'discovery'
        with self.assertRaises(ValueError): portal.validate_complete_report(report,self.directory,0)

    def test_descendant_context_is_accepted_only_when_reproduced_from_raw_tree(self):
        self._check_context_raw_binding('descendants')

    def test_native_hint_context_is_accepted_only_when_reproduced_from_raw_tree(self):
        self._check_context_raw_binding('hint')

    def test_parent_control_context_is_accepted_only_when_reproduced_from_raw_tree(self):
        self._check_context_raw_binding('parent')

    def _check_context_raw_binding(self, basis):
        report = self.fixture(1)
        point = report['checkpoints'][0]
        def bind_checks():
            report['checks'] = point['checks'] = compare_checkpoint(point['label'], point['observations'])
            point['check_ids'] = [c['id'] for c in point['checks']]
            plan = json.loads((self.directory/'plan.json').read_text(encoding='utf-8'))
            plan['checkpoints'][0]['check_ids'] = point['check_ids']
            plan = freeze_plan(plan)
            (self.directory/'plan.json').write_text(json.dumps(plan), encoding='utf-8')
            report['plan_sha256'] = plan['digest']
        def bind_observation(observation):
            path = self.directory/observation['evidence']
            path.write_text(json.dumps(observation), encoding='utf-8')
            report['evidence_hashes'][observation['evidence']] = portal._sha(path)
        for observation in point['observations'].values():
            native = (self.directory/observation['evidence']).with_name('native.json')
            raw = json.loads(native.read_text(encoding='utf-8'))
            window = raw['children'][0]
            window['attributes'].update(visible='true', clickable='false')
            window['children'] = [dict(attributes=dict(type='Row', text='', description='',
                bounds='[0,0][100,30]', visible='true', enabled='true', clickable='true'),
                children=window['children'])]
            if basis in ('hint','parent'):
                window['children'][0]['attributes'].update(type='TextInput', hint='搜索当前页面')
                window['children'][0]['children'] = []
                if basis == 'parent':
                    window['children'][0]['children'] = [dict(attributes=dict(type='Stack', text='',
                        description='', bounds='[0,0][30,30]', visible='true', enabled='true', clickable='true'), children=[])]
            native.write_text(json.dumps(raw), encoding='utf-8')
            report['evidence_hashes'][native.relative_to(self.directory).as_posix()] = portal._sha(native)
            observation.update(scope_application(raw, import_haptest(raw,'fixture'), self.application['bundle']))
            self.assertTrue(any('comparison_context' in n for n in observation['nodes']))
            bind_observation(observation)
        bind_checks()
        self.assertTrue(all(c['status']=='passed' for c in report['checks']))
        portal.validate_complete_report(report, self.directory, 0)
        original = copy.deepcopy(point['observations'])
        for change in ('labels', 'sources', 'omitted-context'):
            with self.subTest(change=change):
                point['observations'] = copy.deepcopy(original)
                for observation in point['observations'].values():
                    row = next(n for n in observation['nodes'] if 'comparison_context' in n
                        and (basis != 'parent' or n['comparison_context']['rule']=='unique-parent-control-v1'))
                    if change == 'labels':
                        if basis == 'hint': row['comparison_context']['hint'] = '猜测提示'
                        elif basis == 'parent': row['comparison_context']['parent_semantic'] = 'id:guessed-parent'
                        else: row['comparison_context']['labels'][0]['text'] = '猜测标签'
                    if change == 'sources':
                        if basis == 'parent': row['comparison_context']['parent_source_path'] = 'root/999'
                        else: row['comparison_context']['source_paths'] = ['root/999']
                    if change == 'omitted-context': row.pop('comparison_context')
                    bind_observation(observation)
                bind_checks()
                with self.assertRaisesRegex(ValueError, '原始层级独立重算'):
                    portal.validate_complete_report(report, self.directory, 0)

if __name__=='__main__': unittest.main()
