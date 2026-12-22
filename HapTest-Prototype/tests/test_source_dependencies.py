import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


class DependencyTests(unittest.TestCase):
    def test_other_declared_modules_and_transitive_local_packages_are_checked_once(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'build-profile.json5').write_text(json.dumps({'modules':[
                {'name':'entry','srcPath':'entry'},{'name':'shared','srcPath':'components/shared'}]}))
            shared=root/'components/shared';shared.mkdir(parents=True)
            library=root/'lib';library.mkdir()
            (shared/'oh-package.json5').write_text(json.dumps({'dependencies':{'lib':'file:../../lib'}}))
            (library/'oh-package.json5').write_text(json.dumps({'dependencies':{
                'shared':'file:../components/shared','missing':'file:missing'}}))
            result=self.inspect(root)
            self.assertEqual({x['manifest'] for x in result['items']},
                             {'components/shared/oh-package.json5','lib/oh-package.json5'})
            self.assertEqual(len(result['items']),2)
            self.assertTrue(any(x['severity']=='error' and '本地依赖缺失' in x['message'] for x in result['issues']))
            self.assertEqual(set(result['scannedManifests']),
                             {'components/shared/oh-package.json5','lib/oh-package.json5'})
            self.assertFalse(result['installationPerformed'])

    def test_unsafe_declared_module_path_is_not_silently_skipped(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'build-profile.json5').write_text(json.dumps({'modules':[{'srcPath':'../outside'}]}))
            self.assertTrue(any(x['severity']=='error' for x in self.inspect(root)['issues']))

    def inspect(self, source):
        from haprepair.source_dependencies import inspect_dependencies
        return inspect_dependencies(source, {'moduleDir':'entry'})

    def test_registry_dependencies_are_reported_without_claiming_installation(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'oh-package.json5').write_text(json.dumps(
                {'dependencies':{'@ohos/example':'^1.2.0'},'devDependencies':{'@ohos/hypium':'1.0.21'}}))
            result=self.inspect(root)
            self.assertEqual(len(result['items']),2)
            self.assertTrue(all(item['resolution']=='unverified' for item in result['items']))
            self.assertEqual({item['severity'] for item in result['issues']},{'warning'})

    def test_missing_and_escaping_local_dependencies_are_blocked(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for version in ('file:../outside','file:missing'):
                (root/'oh-package.json5').write_text(json.dumps({'dependencies':{'lib':version}}))
                self.assertTrue(any(item['severity']=='error' for item in self.inspect(root)['issues']))

    def test_existing_local_package_is_distinct_from_verified_build(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'lib').mkdir(); (root/'lib/oh-package.json5').write_text('{}')
            (root/'oh-package.json5').write_text(json.dumps({'dependencies':{'lib':'file:lib'}}))
            result=self.inspect(root)
            self.assertEqual(result['items'][0]['resolution'],'local_present')
            self.assertFalse(result['buildVerified'])

    def test_malformed_dependency_structure_has_explicit_diagnostic(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for value in ([1],{'x':True},{'../escape':'1.0'}):
                (root/'oh-package.json5').write_text(json.dumps({'dependencies':value}))
                self.assertTrue(any(item['severity']=='error' for item in self.inspect(root)['issues']))
