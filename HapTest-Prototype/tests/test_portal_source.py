import tempfile, unittest
from pathlib import Path
from haprepair.portal_source import export_source, preflight
from haprepair.pipeline import tree_hashes, IGNORED_SOURCE_NAMES

class SourceTests(unittest.TestCase):
    def test_reexport_replaces_old_manifest_without_duplicate_zip_entries(self):
        import json, zipfile
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'src'; root.mkdir()
            (root/'main.ets').write_text('unchanged source',encoding='utf-8')
            old=root/'source-export-manifest.json';old.write_text('{"old":true}',encoding='utf-8')
            hashes=tree_hashes(root,IGNORED_SOURCE_NAMES)
            result=export_source(root,Path(d)/'source.zip',hashes)
            with zipfile.ZipFile(result['path']) as archive:
                names=archive.namelist()
                self.assertEqual(names.count('source-export-manifest.json'),1)
                self.assertEqual(len(names),len(set(names)))
                manifest=json.loads(archive.read('source-export-manifest.json'))
                self.assertNotIn('source-export-manifest.json',manifest['files'])
                self.assertIn('source-export-manifest.json',manifest['excluded'])
                self.assertEqual(archive.read('main.ets'),b'unchanged source')
            self.assertEqual(tree_hashes(root,IGNORED_SOURCE_NAMES),hashes)

    def test_missing_tools_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(preflight(Path(d), {})['status'], 'blocked')
    def test_export_and_drift(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'src'; root.mkdir(); (root/'main.ets').write_text('hello'); (root/'.env').write_text('secret')
            hashes=tree_hashes(root,IGNORED_SOURCE_NAMES)
            result=export_source(root,Path(d)/'source.zip',hashes)
            with zipfile.ZipFile(result['path']) as z:
                self.assertIn('main.ets',z.namelist()); self.assertNotIn('.env',z.namelist())
            with self.assertRaises(FileExistsError): export_source(root,Path(d)/'source.zip',hashes)
            (root/'main.ets').write_text('changed')
            with self.assertRaises(ValueError): export_source(root,Path(d)/'other.zip',hashes)


class QualificationTests(unittest.TestCase):
    def test_device_and_sdk_diagnostics_preserve_actual_declarations(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'source';root.mkdir();tools=self.fixture(root,'6.1.1(24)')
            path=root/'components/feature/src/main/module.json5'
            data=json.loads(path.read_text(encoding='utf-8'));data['module']['deviceTypes']=['phone','tablet']
            path.write_text(json.dumps(data))
            result=preflight(root,tools)
            issue=next(i for i in result['issues'] if i['code']=='unsupported_devices')
            self.assertEqual(issue['declaredDeviceTypes'],['phone','tablet'])
            self.assertEqual(issue['missingDeviceTypes'],['2in1'])
            self.assertIn('已声明 phone、tablet',issue['message'])
            self.assertIn('缺少 2in1',issue['message'])
            for issue in (i for i in result['issues'] if i['code']=='unsupported_sdk'):
                self.assertEqual(issue['declaredValue'],'6.1.1(24)')
                self.assertEqual(issue['requiredApi'],24)
                self.assertEqual(issue['installedApis'],[21])
                self.assertIn('24',issue['message']);self.assertIn('21',issue['message'])
            self.assertEqual(json.loads(path.read_text())['module']['deviceTypes'],['phone','tablet'])

    def fixture(self, root, version='6.0.1(21)'):
        import json
        from tests.test_portal_application import ApplicationTests
        ApplicationTests().project(root)
        profile=root/'build-profile.json5'; data=json.loads(profile.read_text(encoding='utf-8')); data['app']={'products':[{'name':'default','compatibleSdkVersion':version,'targetSdkVersion':version}]}; profile.write_text(json.dumps(data))
        sdk=root.parent/'sdk'; (sdk/'default').mkdir(parents=True,exist_ok=True); (sdk/'default/sdk-pkg.json').write_text(json.dumps({'data':{'apiVersion':'21'}}))
        tools={name:{'path':str(sdk)} for name in ('node','hvigor','ohpm','java','sdk')}
        return tools
    def test_numeric_and_string_sdk_unrelated_stage(self):
        for version in (21,'6.0.1(21)'):
            with tempfile.TemporaryDirectory() as d:
                root=Path(d)/'source'; root.mkdir(); tools=self.fixture(root,version)
                result=preflight(root,tools)
                self.assertEqual(result['status'],'ready',result)
                self.assertEqual(result['application']['bundle'],'org.example.alpha')
    def test_unsupported_sdk_and_device_and_missing_metadata(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'source'; root.mkdir(); tools=self.fixture(root,99)
            self.assertIn('unsupported_sdk',[i['code'] for i in preflight(root,tools)['issues']])
            path=root/'components/feature/src/main/module.json5'; data=json.loads(path.read_text(encoding='utf-8')); data['module']['deviceTypes']=['phone']; path.write_text(json.dumps(data))
            self.assertIn('unsupported_devices',[i['code'] for i in preflight(root,tools)['issues']])
            (Path(tools['sdk']['path'])/'default/sdk-pkg.json').unlink()
            self.assertIn('sdk_ambiguous',[i['code'] for i in preflight(root,tools)['issues']])
    def test_traversal_and_symlink(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'source'; root.mkdir(); tools=self.fixture(root)
            path=root/'build-profile.json5'; data=json.loads(path.read_text(encoding='utf-8')); data['modules'][0]['srcPath']='../escape'; path.write_text(json.dumps(data))
            self.assertEqual(preflight(root,tools)['status'],'blocked')
            try: (root/'link').symlink_to(root/'AppScope',target_is_directory=True)
            except OSError: self.skipTest('Host cannot create symlinks')
            with self.assertRaises(ValueError): export_source(root,Path(d)/'out.zip',{})
    def test_cache_credentials_manifest_and_inside_destination(self):
        import json, zipfile
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'src'; root.mkdir()
            for name in ('main.ets','.env.production','credentials.json','signing.p12'):
                (root/name).write_text('data')
            (root/'build').mkdir(); (root/'build/artifact.hap').write_text('build')
            hashes=tree_hashes(root,IGNORED_SOURCE_NAMES)
            with self.assertRaises(ValueError): export_source(root,root/'output.zip',hashes)
            result=export_source(root,Path(d)/'out.zip',hashes)
            with zipfile.ZipFile(result['path']) as z:
                self.assertEqual(set(z.namelist()),{'main.ets','source-export-manifest.json'})
                manifest=json.loads(z.read('source-export-manifest.json'))
                self.assertEqual(manifest['files'],{'main.ets':hashes['main.ets']})
    def test_application_icon_bytes_preserved(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'src'; icon=root/'entry/src/main/resources/base/media/icon.png'; icon.parent.mkdir(parents=True); icon.write_bytes(b'\x89PNG\r\n\x1a\nicon')
            result=export_source(root,Path(d)/'source.zip',tree_hashes(root,IGNORED_SOURCE_NAMES))
            with zipfile.ZipFile(result['path']) as archive:
                self.assertEqual(archive.read(icon.relative_to(root).as_posix()),icon.read_bytes())
    def test_signing_and_registry_secrets_removed(self):
        import json, zipfile
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'src'; root.mkdir(); tools=self.fixture(root)
            path=root/'build-profile.json5'; profile=json.loads(path.read_text(encoding='utf-8')); profile['app']['signingConfigs']=[{'password':'SENTINEL_SECRET'}]; path.write_text(json.dumps(profile))
            (root/'.NPMRC').write_text('SENTINEL_SECRET'); (root/'.ohpmrc').write_text('SENTINEL_SECRET')
            result=export_source(root,Path(d)/'out.zip',tree_hashes(root,IGNORED_SOURCE_NAMES))
            with zipfile.ZipFile(result['path']) as z:
                for name in z.namelist(): self.assertNotIn(b'SENTINEL_SECRET',z.read(name))
                manifest=json.loads(z.read('source-export-manifest.json')); self.assertIn('build-profile.json5',manifest['sanitized'])
            profile['app']['products']=[None]; path.write_text(json.dumps(profile))
            self.assertEqual(preflight(root,tools)['status'],'blocked')
