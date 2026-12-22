import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from haprepair.portal_application import inspect_project, read_hap, select_hap, build_command

class ApplicationTests(unittest.TestCase):
    def project(self, root, module='feature', bundle='org.example.alpha', ability='Launcher'):
        def write(path, value):
            target=root/path; target.parent.mkdir(parents=True,exist_ok=True); target.write_text(json.dumps(value),encoding='utf-8')
        write(Path('AppScope/app.json5'), {'app':{'bundleName':bundle}})
        write(Path('build-profile.json5'), {'modules':[{'name':module,'srcPath':'./components/'+module}]})
        directory=Path('components')/module
        metadata={'name':module,'type':'entry','mainElement':ability,'deviceTypes':['phone','tablet','2in1'],'pages':'$profile:main_pages','abilities':[{'name':ability,'exported':True,'skills':[{'entities':['entity.system.home'],'actions':['ohos.want.action.home']}]}]}
        write(directory/'src/main/module.json5',{'module':metadata})
        write(directory/'src/main/resources/base/profile/main_pages.json',{'src':['pages/Home','pages/Settings']})
        return metadata

    def test_two_unrelated_projects_and_json5(self):
        for mod,bundle,ability in [('feature','org.alpha.notes','Start'),('console','com.beta.tools','Main')]:
            with tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); self.project(root,mod,bundle,ability)
                path=root/'AppScope/app.json5'
                path.write_text("// misleading bundleName: 'bad'\n{app: {bundleName: '"+bundle+"',}, /* hi */}",encoding='utf-8')
                result=inspect_project(root)
                self.assertEqual((result['bundle'],result['module'],result['ability']),(bundle,mod,ability))
                self.assertEqual(result['moduleDir'],'components/'+mod)
                self.assertEqual(result['pages'],['pages/Home','pages/Settings'])
                self.assertFalse(result['legacySupported'])
                self.assertEqual(build_command(['hvigor','-p','module=entry@default'],result),['hvigor','-p','module='+mod+'@default'])

    def test_invalid_and_ambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); self.project(root,bundle='$string:bundle')
            with self.assertRaises(ValueError): inspect_project(root)
            metadata=self.project(root)
            metadata['abilities'].append(dict(metadata['abilities'][0],name='Other'))
            (root/'components/feature/src/main/module.json5').write_text(json.dumps({'module':metadata}))
            with self.assertRaises(ValueError): inspect_project(root)
        with self.assertRaises(ValueError): build_command(['module=entry@default','module=x@default'],{'module':'feature'})

    def test_comments_inside_strings_and_missing_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); self.project(root)
            path=root/'AppScope/app.json5'
            path.write_text("{app:{bundleName:'org.example.alpha', description:'https://x/*literal*/',},}",encoding='utf-8')
            self.assertEqual(inspect_project(root)['bundle'],'org.example.alpha')
            (root/'components/feature/src/main/resources/base/profile/main_pages.json').unlink()
            with self.assertRaises(ValueError): inspect_project(root)

    def test_hap_metadata_and_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); metadata=self.project(root); app=inspect_project(root)
            outputs=root/app['moduleDir']/'build/default/outputs/default'; outputs.mkdir(parents=True)
            hap=outputs/'feature-default-unsigned.hap'
            with zipfile.ZipFile(hap,'w') as archive: archive.writestr('module.json',json.dumps({'app':{'bundleName':app['bundle']},'module':metadata}))
            self.assertEqual(read_hap(hap)['ability'],'Launcher')
            self.assertEqual(select_hap(root,app),hap)
            (outputs/'other-unsigned.hap').write_bytes(b'bad')
            with self.assertRaises(ValueError): select_hap(root,app)
            with zipfile.ZipFile(hap,'a') as archive: archive.writestr('nested/module.json','{}')
            with self.assertRaises(ValueError): read_hap(hap)

if __name__=='__main__': unittest.main()
