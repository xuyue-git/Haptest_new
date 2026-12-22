import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from haprepair.consistency_repair import apply
class RepairTests(unittest.TestCase):
 def test_missing_handoff_refused(self):
  with TemporaryDirectory() as tmp:
   with self.assertRaises((ValueError,OSError)): apply(Path(tmp),Path(tmp)/'missing.json')

import json
from unittest.mock import patch
from tests.test_portal_consistency import DynamicPortalTests, replace_fixture_text
from haprepair import consistency_repair as repair
from haprepair.consistency_discovery import compare_checkpoint
class FullRepairTests(DynamicPortalTests):
 def test_explicit_source_ranges_restrict_context_and_patch(self):
  import inspect
  self.assertIn('source_ranges',inspect.signature(repair.prepare).parameters)
  report=self.make_failure();name='feature/src/main/ets/pages/Main.ets'
  page=self.source/name;page.write_text('Text("outside")\nText("original")\n',encoding='utf-8')
  original=json.loads(report.read_text(encoding='utf-8'));original['source_hashes']=repair.hashes(self.source)
  from haprepair.consistency_discovery import freeze_plan
  plan=json.loads((self.directory/'plan.json').read_text(encoding='utf-8'));plan['source_hashes']=original['source_hashes'];plan=freeze_plan({k:v for k,v in plan.items() if k!='digest'})
  (self.directory/'plan.json').write_text(json.dumps(plan));original['plan_sha256']=plan['digest'];report.write_text(json.dumps(original));(self.directory.parent/'consistency-build.json').write_text(json.dumps({k:original[k] for k in ('source','source_hashes','hap_sha256')}))
  output=self.root/'scoped';candidate=self.root/'scoped-candidate'
  repair.prepare(report,output,candidate,source_ranges={name:[[2,2]]})
  handoff=json.loads((output/'model-handoff.json').read_text(encoding='utf-8'));payload=json.loads(handoff['messages'][-1]['content'])
  self.assertEqual(handoff['source_ranges'],{name:[[2,2]]})
  self.assertEqual(handoff['source_hashes'],{name:original['source_hashes'][name]})
  self.assertEqual(handoff['original_source_hashes'],original['source_hashes'])
  self.assertNotIn('outside',payload['files'][name]);self.assertIn('Text("original")',payload['files'][name])
  response=self.root/'scoped-response.json';response.write_text(json.dumps({'rationale':'fixture','edits':[{'path':name,'old':'outside','new':'forbidden'}]}))
  with self.assertRaises(ValueError):repair.apply(output,response)
  self.assertFalse((output/'patch.json').exists())
  response.write_text(json.dumps({'rationale':'fixture','edits':[{'path':name,'old':'original','new':'fixed'}]}));repair.apply(output,response)
  self.assertEqual((candidate/name).read_text(encoding='utf-8'),'Text("outside")\nText("fixed")\n')
  self.assertEqual(page.read_text(encoding='utf-8'),'Text("outside")\nText("original")\n')
 def test_invalid_source_scope_refuses_before_creating_candidate(self):
  import inspect
  self.assertIn('source_ranges',inspect.signature(repair.prepare).parameters)
  report=self.make_failure();name='feature/src/main/ets/pages/Main.ets'
  for i,scope in enumerate([{}, {'AppScope/app.json5':[[1,1]]},{name:[[0,1]]},{name:[[1,999]]}]):
   with self.subTest(scope=scope):
    output=self.root/f'invalid-scope-{i}';candidate=self.root/f'invalid-candidate-{i}'
    with self.assertRaises(ValueError):repair.prepare(report,output,candidate,source_ranges=scope)
    self.assertFalse(output.exists());self.assertFalse(candidate.exists())
 def test_optional_local_repair_images_use_bound_upright_inputs(self):
  report=self.make_failure();output=self.root/'with-images'
  repair.prepare(report,output,self.root/'candidate-with-images',include_images=True)
  handoff=json.loads((output/'model-handoff.json').read_text(encoding='utf-8'))
  self.assertEqual([image['role'] for image in handoff['images']],list(repair.ROLES))
  self.assertTrue(all(image['input_transform']=='flipY' for image in handoff['images']))
  self.assertTrue(all(Path(image['path']).is_relative_to(self.directory) for image in handoff['images']))
  self.assertIn('RAW normalized',handoff['messages'][-1]['content'])
 def make_failure(self):
  def write(name,value):
   p=self.source/name; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(json.dumps(value),encoding='utf-8')
  write('AppScope/app.json5',{'app':{'bundleName':self.application['bundle']}})
  write('build-profile.json5',{'modules':[{'name':'feature','srcPath':'./feature'}]})
  write('feature/src/main/module.json5',{'module':{'name':'feature','type':'entry','mainElement':'Launcher','deviceTypes':list(repair.ROLES),'pages':'$profile:main_pages','abilities':[{'name':'Launcher','exported':True,'skills':[{'entities':['entity.system.home'],'actions':['ohos.want.action.home']}]}]}})
  write('feature/src/main/resources/base/profile/main_pages.json',{'src':['pages/Main']})
  page=self.source/'feature/src/main/ets/pages/Main.ets'; page.parent.mkdir(parents=True); page.write_text('Text("original")')
  report=self.fixture(1); point=report['checkpoints'][0]
  replace_fixture_text(report,self.directory,'tablet','different')
  point['checks']=compare_checkpoint(point['label'],point['observations']); report['checks']=point['checks']; report['verdict']='failed'
  path=self.directory/'report.json'; path.write_text(json.dumps(report),encoding='utf-8'); return path
 def test_prepare_apply_stale_and_whitelist(self):
  report=self.make_failure(); output=self.root/'repair'; candidate=self.root/'candidate'
  repair.prepare(report,output,candidate)
  response=self.root/'response.json'
  for edits in ([],[{'path':'AppScope/app.json5','old':'x','new':'y'}]):
   response.write_text(json.dumps({'rationale':'fixture','edits':edits}))
   with self.assertRaises(ValueError): repair.apply(output,response)
  response.write_text(json.dumps({'rationale':'fixture','edits':[{'path':'feature/src/main/ets/pages/Main.ets','old':'original','new':'fixed'}]}))
  repair.apply(output,response)
  self.assertIn('fixed',(candidate/'feature/src/main/ets/pages/Main.ets').read_text(encoding='utf-8'))
  self.assertIn('original',(self.source/'feature/src/main/ets/pages/Main.ets').read_text(encoding='utf-8'))
  (output/'plan.json').write_text('{}')
  with self.assertRaises(ValueError): repair.build(output)
 def test_healthy_report_cannot_prepare(self):
  report=self.make_failure(); original=json.loads(report.read_text(encoding='utf-8')); original['verdict']='passed'; report.write_text(json.dumps(original))
  with self.assertRaises(ValueError): repair.prepare(report,self.root/'repair',self.root/'candidate')
 def test_generic_build_and_regression_refusal(self):
  report=self.make_failure(); output=self.root/'repair'; candidate=self.root/'candidate'; repair.prepare(report,output,candidate)
  response=self.root/'response.json'; response.write_text(json.dumps({'rationale':'fixture','edits':[{'path':'feature/src/main/ets/pages/Main.ets','old':'original','new':'fixed'}]})); repair.apply(output,response)
  tools=self.root/'out/harmony-app-qualification-20261018/toolchain.json'; tools.parent.mkdir(parents=True); tools.write_text(json.dumps({'command':['fake','module=entry@default'],'session_environment':{}}))
  import shutil
  from types import SimpleNamespace
  def fake(command,**kwargs):
   self.assertEqual(command,['fake','module=feature@default'])
   kwargs['stdout'].write('BUILD SUCCESSFUL')
   hap=candidate/'feature/build/default/outputs/default/feature-default-unsigned.hap'; hap.parent.mkdir(parents=True); shutil.copyfile(self.hap,hap)
   return SimpleNamespace(returncode=0)
  with patch.object(repair,'ROOT',self.root),patch.object(repair.subprocess,'run',side_effect=fake): record=repair.build(output)
  self.assertEqual(record['application']['module'],'feature')
  self.assertEqual(record['source_hashes'],repair.hashes(candidate))
  with self.assertRaises(ValueError): repair.accept(output,report)
  after=json.loads(report.read_text(encoding='utf-8')); after.update(verdict='passed',source=str(candidate),source_hashes=record['source_hashes'],hap=record['hap'],hap_sha256=record['hap_sha256'],plan_mode='replay')
  plan=json.loads((output/'plan.json').read_text(encoding='utf-8')); after['replay_origin']={k:plan[k] for k in ('source_hashes','hap_sha256')}
  retest_dir=self.root/'child/consistency'; shutil.copytree(self.directory,retest_dir)
  point=after['checkpoints'][0]
  replace_fixture_text(after,retest_dir,'tablet',next(n['text'] for n in point['observations']['phone']['nodes'] if n.get('key')=='content-0'))
  point['checks']=compare_checkpoint(point['label'],point['observations']); after['checks']=point['checks']
  (retest_dir.parent/'consistency-build.json').write_text(json.dumps({k:after[k] for k in ('source','source_hashes','hap_sha256')}))
  retest=retest_dir/'report.json'; retest.write_text(json.dumps(after),encoding='utf-8')
  self.assertTrue(repair.accept(output,retest)['accepted'])
  (candidate/'feature/src/main/ets/pages/Main.ets').write_text('drift')
  with self.assertRaises(ValueError): repair.accept(output,retest)
 def test_large_source_budget_and_explicit_oversize_refusal(self):
  report=self.make_failure()
  page=self.source/'feature/src/main/ets/pages/Main.ets'; page.write_text('x'*193474)
  # Refresh the evidence fixture after source change, preserving actual failed observations.
  original=json.loads(report.read_text(encoding='utf-8')); current=repair.hashes(self.source)
  original['source_hashes']=current
  from haprepair.consistency_discovery import freeze_plan
  plan=json.loads((self.directory/'plan.json').read_text(encoding='utf-8')); plan['source_hashes']=current; plan=freeze_plan({k:v for k,v in plan.items() if k!='digest'})
  (self.directory/'plan.json').write_text(json.dumps(plan)); original['plan_sha256']=plan['digest']; report.write_text(json.dumps(original))
  (self.directory.parent/'consistency-build.json').write_text(json.dumps({k:original[k] for k in ('source','source_hashes','hap_sha256')}))
  output=self.root/'large'; repair.prepare(report,output,self.root/'large-candidate')
  handoff=json.loads((output/'model-handoff.json').read_text(encoding='utf-8')); payload=json.loads(handoff['messages'][-1]['content']); self.assertEqual(len(payload['files']['feature/src/main/ets/pages/Main.ets']),193474); self.assertIn('THREE-DEVICE SEMANTIC CONSISTENCY',payload['task'])
  page.write_text('x'*512001); original['source_hashes']=repair.hashes(self.source); plan['source_hashes']=original['source_hashes']; plan=freeze_plan({k:v for k,v in plan.items() if k!='digest'}); (self.directory/'plan.json').write_text(json.dumps(plan)); original['plan_sha256']=plan['digest']; report.write_text(json.dumps(original)); (self.directory.parent/'consistency-build.json').write_text(json.dumps({k:original[k] for k in ('source','source_hashes','hap_sha256')}))
  with self.assertRaises(ValueError): repair.prepare(report,self.root/'oversize',self.root/'oversize-candidate')
  self.assertFalse((self.root/'oversize').exists())
