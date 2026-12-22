"""Window decorations must not masquerade as application consistency failures."""
import copy
import unittest

from haprepair.evidence import import_haptest
from scripts.consistency_dynamic import scope_application
from haprepair.native_scope import preparation_blocker
from haprepair.consistency_discovery import inspect_ui, compare_checkpoint, navigation_candidates


def node(kind, identity='', text='', children=(), clickable=False, **attributes):
    return {'attributes': dict(dict(type=kind, id=identity, key=identity, text=text, description='',
            bounds='[0,0][200,300]', enabled='true', visible='true',
            clickable=str(clickable).lower()), **attributes), 'children': list(children)}


def desktop():
    title = node('DecorBar', 'ContainerModalTitleRow', children=[node('Row', children=[
        node('Row', children=[node('Image', 'enhanceAppIcon'), node('Text', 'enhanceAppLabel', 'Window title')])])])
    body = node('Stack', 'ContainerModalStack', children=[node('Text', 'content', 'Actual app'),
        node('Button', 'EnhanceCloseBtn', 'Business control', clickable=True),
        node('Dialog', children=[node('Text', 'dialog', 'Application dialog')])])
    controls = node('Row', 'containerModalButtonRowId', children=[
        node('Button', identity, children=[node('Image')], clickable=True)
        for identity in ('EnhanceMaximizeBtn', 'EnhanceMinimizeBtn', 'EnhanceCloseBtn')])
    modal = node('ContainerModal', children=[node('Column', children=[title, body]), node('Row', children=[controls])])
    return node('', children=[node('root', children=[modal], bundleName='org.sample.app', focused='true')])


def scoped(raw):
    return scope_application(raw, import_haptest(raw, 'fixture'), 'org.sample.app')


class NativeScopeTests(unittest.TestCase):
    def test_unique_interactive_child_of_observed_parent_compares_relation_and_state_only(self):
        obs = {}
        for role in ('phone', 'tablet', '2in1'):
            parent = node('TextInput', hint='••••••', clickable=True, children=[
                node('Stack', clickable=True, children=[node('SymbolGlyph')])])
            children = [parent] if role == 'phone' else [node('Column', children=[parent])]
            raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=children)])
            result = scoped(raw)
            child = next(n for n in result['nodes'] if n['type']=='Stack')
            context = child['comparison_context']
            self.assertEqual(context['rule'], 'unique-parent-control-v1')
            self.assertEqual(context['parent_semantic'], 'hint:["TextInput", "••••••"]')
            self.assertEqual(context['source_paths'], [child['path']])
            self.assertEqual(context['parent_source_path'], child['path'].rsplit('/',1)[0])
            self.assertEqual((child['text'],child['description'],child['match']), ('','','structural-path'))
            obs[role] = dict(result, foreground_verified=True, screenshot=role+'.png', evidence=role+'.json')
        checks = compare_checkpoint('相对控件', obs)
        self.assertEqual(len(checks), 5)  # Three actual hint checks, two relationship/state checks.
        self.assertTrue(all(c['status']=='passed' for c in checks))
        self.assertEqual(len({inspect_ui(ev)['fingerprint'] for ev in obs.values()}),1)
        for ev in obs.values():
            child = next(n for n in inspect_ui(ev)['anchors'].values() if n['type']=='Stack')
            self.assertTrue(child['comparison_only'])
            self.assertEqual(child['selector'], {})
        self.assertFalse(navigation_candidates(obs)['actions'])

    def test_parent_relation_requires_unique_parent_and_fully_known_direct_interactions(self):
        for variant in ('repeated-parent', 'repeated-parent-id', 'two-children', 'two-types',
                        'unknown-sibling-clickable', 'unknown-sibling-type', 'hidden-parent',
                        'unknown-parent-visible', 'intervening-wrapper', 'unlabeled-parent'):
            with self.subTest(variant=variant):
                child = node('Stack', clickable=True, children=[node('SymbolGlyph')])
                parent = node('TextInput', hint='••••••', clickable=True, children=[child])
                raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=[parent])])
                if variant=='repeated-parent': raw['children'][0]['children'].append(copy.deepcopy(parent))
                if variant=='repeated-parent-id':
                    parent['attributes']['id']='field'
                    raw['children'][0]['children'].append(copy.deepcopy(parent))
                if variant=='two-children': parent['children'].append(copy.deepcopy(child))
                if variant=='two-types': parent['children'].append(node('Button', clickable=True))
                if variant.startswith('unknown-sibling'):
                    sibling=node('Text', text='Label')
                    sibling['attributes'].pop('clickable' if variant.endswith('clickable') else 'type')
                    parent['children'].append(sibling)
                if variant=='hidden-parent': parent['attributes']['visible']='false'
                if variant=='unknown-parent-visible': parent['attributes'].pop('visible')
                if variant=='intervening-wrapper': parent['children']=[node('Column',children=[child])]
                if variant=='unlabeled-parent': parent['attributes']['hint']=''
                result=scoped(raw)
                self.assertTrue(all('comparison_context' not in n for n in result['nodes'] if n['type']=='Stack'))

    def test_relation_missing_child_or_unknown_state_never_passes(self):
        obs={}
        for role in ('phone','tablet','2in1'):
            raw=node('',children=[node('root',bundleName='org.sample.app',focused='true',children=[
                node('TextInput',hint='••••••',clickable=True,children=[node('Stack',clickable=True)])])])
            if role=='tablet': raw['children'][0]['children'][0]['children'][0]['attributes'].pop('enabled')
            obs[role]=dict(scoped(raw),foreground_verified=True,screenshot=role+'.png',evidence=role+'.json')
        self.assertTrue(any(c['kind']=='state' and c['status']=='error' for c in compare_checkpoint('未知',obs)))
        obs['tablet']['nodes']=[n for n in obs['tablet']['nodes'] if n['type']!='Stack']
        self.assertTrue(any(c['kind']=='presence' and c['status']=='failed' for c in compare_checkpoint('缺失',obs)))

    def test_visible_descendants_supply_comparison_context_without_changing_native_labels(self):
        raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=[
            node('Row', clickable=True, children=[node('Text', text='设置'),
                node('Button', text='删除', clickable=True),
                node('Column', visible='false', children=[node('Text', text='隐藏内容')])])])])
        result = scoped(raw)
        row = next(n for n in result['nodes'] if n['type'] == 'Row')
        self.assertEqual((row['key'], row['match'], row['text'], row['description']),
                         ('root/0/0', 'structural-path', '', ''))
        self.assertEqual(row['comparison_context'], dict(rule='visible-descendant-labels-v1',
            labels=[dict(text='设置', description='')], source_paths=['root/0/0/0'],
            excluded_interactive_paths=['root/0/0/1']))
        observations = {role: dict(result, foreground_verified=True, screenshot=role+'/screen.png',
            evidence=role+'/evidence.json') for role in ('phone', 'tablet', '2in1')}
        inspected = inspect_ui(observations['phone'])
        anchor = next(n for n in inspected['anchors'].values() if n['type'] == 'Row')
        self.assertTrue(anchor['comparison_only'])
        self.assertEqual(anchor['selector'], {})
        nav = navigation_candidates(observations)
        self.assertFalse(nav['actions'])
        self.assertTrue(any('仅用于比较' in s['reason'] for s in nav['skipped']))

    def test_hidden_unknown_or_nested_interactive_content_does_not_invent_context(self):
        for variant in ('hidden-child', 'unknown-child', 'hidden-parent', 'unknown-parent',
                        'hidden-window', 'unknown-window', 'numeric-visible', 'numeric-clickable',
                        'unknown-clickable', 'nested-interactive', 'direct-label', 'stable-id', 'duplicate-id'):
            with self.subTest(variant=variant):
                child = node('Text', text='设置')
                row = node('Row', clickable=True, children=[child])
                wrapper = node('Column', children=[row])
                window = node('root', bundleName='org.sample.app', focused='true', children=[wrapper])
                raw = node('', children=[window])
                if variant == 'hidden-child': child['attributes']['visible'] = 'false'
                if variant == 'unknown-child': child['attributes'].pop('visible')
                if variant == 'hidden-parent': wrapper['attributes']['visible'] = 'false'
                if variant == 'unknown-parent': wrapper['attributes'].pop('visible')
                if variant == 'hidden-window': window['attributes']['visible'] = 'false'
                if variant == 'unknown-window': window['attributes'].pop('visible')
                if variant == 'numeric-visible': child['attributes']['visible'] = 1
                if variant == 'numeric-clickable': child['attributes']['clickable'] = 0
                if variant == 'unknown-clickable': child['attributes'].pop('clickable')
                if variant == 'nested-interactive': child['attributes']['clickable'] = 'true'
                if variant == 'direct-label': row['attributes']['text'] = '原生标签'
                if variant in ('stable-id', 'duplicate-id'): row['attributes']['id'] = 'row'
                if variant == 'duplicate-id': wrapper['children'].append(copy.deepcopy(row))
                self.assertTrue(all('comparison_context' not in n for n in scoped(raw)['nodes'] if n['type']=='Row'))

    def test_comparison_context_ignores_layout_order_but_never_pairs_duplicate_items(self):
        def observed(children):
            raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=children)])
            return dict(scoped(raw), foreground_verified=True, screenshot='screen.png', evidence='evidence.json')
        unique = node('Row', clickable=True, children=[node('Text', text='设置'), node('Text', text='选项')])
        other = copy.deepcopy(unique)
        other['children'].reverse()
        obs = {'phone': observed([unique]), 'tablet': observed([node('Column', children=[other])]),
               '2in1': observed([other])}
        rows = compare_checkpoint('容器', obs)
        self.assertTrue(rows and all(c['status']=='passed' for c in rows))
        self.assertEqual(len({inspect_ui(ev)['fingerprint'] for ev in obs.values()}), 1)
        repeated = node('ListItem', clickable=True, children=[node('Text', text='无标题')])
        for role in obs:
            obs[role] = observed([repeated, copy.deepcopy(repeated)])
        inspected = inspect_ui(obs['phone'])
        self.assertEqual(len(inspected['ambiguous']), 1)
        self.assertFalse(inspected['anchors'])
        self.assertTrue(any(c['kind']=='ambiguity' and c['status']=='error' for c in compare_checkpoint('重复', obs)))
        self.assertFalse(navigation_candidates(obs)['actions'])

    def test_changed_descendant_label_stays_a_presence_difference_with_unknown_correspondence(self):
        obs = {}
        for role, label in (('phone','设置'), ('tablet','选项'), ('2in1','设置')):
            raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=[
                node('Row', clickable=True, children=[node('Text', text=label)])])])
            obs[role] = dict(scoped(raw), foreground_verified=True, screenshot=role+'.png', evidence=role+'.json')
        rows = compare_checkpoint('改名', obs)
        self.assertEqual(sum(c['kind']=='presence' and c['status']=='failed' for c in rows), 2)
        self.assertFalse(navigation_candidates(obs)['actions'])

    def test_descendant_multiplicity_is_preserved_without_guessing_instance_pairing(self):
        obs = {}
        for role, count in (('phone',1), ('tablet',2), ('2in1',2)):
            raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=[
                node('Row', clickable=True, children=[node('Text', text='选项') for _ in range(count)])])])
            result = scoped(raw)
            context = next(n['comparison_context'] for n in result['nodes'] if n['type']=='Row')
            self.assertEqual(len(context['labels']), count)
            obs[role] = dict(result, foreground_verified=True, screenshot=role+'.png', evidence=role+'.json')
        checks = compare_checkpoint('标签次数', obs)
        self.assertEqual(sum(c['kind']=='presence' and c['status']=='failed' for c in checks), 2)

    def test_comparison_context_does_not_mask_unknown_container_state(self):
        raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=[
            node('Row', clickable=True, children=[node('Text', text='设置')])])])
        raw['children'][0]['children'][0]['attributes'].pop('enabled')
        result = scoped(raw)
        obs = {role:dict(result, foreground_verified=True, screenshot=role+'.png', evidence=role+'.json')
               for role in ('phone','tablet','2in1')}
        checks = compare_checkpoint('未知状态', obs)
        self.assertTrue(any(c['kind']=='state' and c['status']=='error' for c in checks))
        self.assertFalse(navigation_candidates(obs)['actions'])

    def test_empty_description_does_not_discard_observed_native_input_hint(self):
        obs = {}
        for role in ('phone','tablet','2in1'):
            raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=[
                node('TextInput', hint='搜索笔记标题或内容', clickable=True)])])
            result = scoped(raw)
            control = next(n for n in result['nodes'] if n['type']=='TextInput')
            self.assertEqual((control['text'], control['description'], control['match']), ('','','structural-path'))
            self.assertEqual(control['comparison_context'], dict(rule='visible-native-hint-v1',
                hint='搜索笔记标题或内容', source_paths=['root/0/0']))
            obs[role] = dict(result, foreground_verified=True, screenshot=role+'.png', evidence=role+'.json')
        checks = compare_checkpoint('输入提示', obs)
        self.assertEqual(len(checks), 3)
        self.assertTrue(all(c['status']=='passed' for c in checks))
        self.assertEqual(next(c for c in checks if c['kind']=='text')['actual'],
            dict.fromkeys(('phone','tablet','2in1'), '搜索笔记标题或内容'))
        self.assertFalse(navigation_candidates(obs)['actions'])

    def test_hint_identity_never_hides_visibility_or_label_ambiguity(self):
        for variant in ('unknown-parent', 'hidden-input', 'invalid-hint', 'blank-hint', 'direct-label', 'stable-id'):
            with self.subTest(variant=variant):
                control = node('TextInput', hint='搜索', clickable=True)
                wrapper = node('Column', children=[control])
                raw = node('', children=[node('root', bundleName='org.sample.app', focused='true', children=[wrapper])])
                if variant=='unknown-parent': wrapper['attributes'].pop('visible')
                if variant=='hidden-input': control['attributes']['visible']='false'
                if variant=='invalid-hint': control['attributes']['hint']=['not text']
                if variant=='blank-hint': control['attributes']['hint']='   '
                if variant=='direct-label': control['attributes']['text']='已有标签'
                if variant=='stable-id': control['attributes']['id']='input'
                result=scoped(raw)
                self.assertTrue(all('comparison_context' not in n for n in result['nodes'] if n['type']=='TextInput'))
        repeated=node('TextInput',hint='搜索',clickable=True)
        raw=node('',children=[node('root',bundleName='org.sample.app',focused='true',children=[repeated,copy.deepcopy(repeated)])])
        result=dict(scoped(raw),foreground_verified=True,screenshot='s.png',evidence='e.json')
        self.assertTrue(inspect_ui(result)['ambiguous'])
        self.assertFalse(navigation_candidates({role:result for role in ('phone','tablet','2in1')})['actions'])

    def test_changed_hint_is_not_matched_by_position_or_container_path(self):
        obs = {}
        for role, hint in (('phone','搜索'), ('tablet','查找'), ('2in1','搜索')):
            raw=node('',children=[node('root',bundleName='org.sample.app',focused='true',children=[
                node('TextInput',hint=hint,clickable=True)])])
            obs[role]=dict(scoped(raw),foreground_verified=True,screenshot=role+'.png',evidence=role+'.json')
        checks=compare_checkpoint('提示不同',obs)
        self.assertEqual(sum(c['kind']=='presence' and c['status']=='failed' for c in checks),2)
        self.assertEqual(len({inspect_ui(ev)['fingerprint'] for ev in obs.values()}),2)
        self.assertFalse(navigation_candidates(obs)['actions'])

    def test_ordinary_keyboard_foreign_app_and_background_consent_are_not_initialization_blockers(self):
        def prompt(bundle='com.huawei.hmos.inputmethod', focused='true'):
            return node('', children=[node('root',bundleName=bundle,focused=focused,children=[
                node('Text',text='小艺输入法'),node('Text',text='本应用需要联网，详情参阅隐私声明。'),
                node('Button','Paf.Permission.button_cancel','取消',clickable=True),
                node('Button','Paf.Permission.button_confirm','同意',clickable=True)])])
        self.assertIsNotNone(preparation_blocker(prompt()))
        for raw in (prompt('org.sample.app'),prompt(focused='false'),node('',children=[
                node('root',bundleName='com.huawei.hmos.inputmethod',focused='true',children=[node('Text',text='小艺输入法')])])):
            self.assertIsNone(preparation_blocker(raw))
        raw=prompt();raw['children'].append(node('root',bundleName='org.sample.app',focused='true'))
        self.assertIsNone(preparation_blocker(raw))
        for variant in ('hidden-leaves','hidden-parent','unknown-parent'):
            with self.subTest(variant=variant):
                raw=prompt();window=raw['children'][0]
                if variant=='hidden-leaves':
                    for child in window['children']:child['attributes']['visible']='false'
                else:
                    dialog=node('Dialog',children=window['children'])
                    if variant=='hidden-parent':dialog['attributes']['visible']='false'
                    else:dialog['attributes'].pop('visible')
                    window['children']=[dialog]
                window['children'].append(node('Text',text='Normal keyboard'))
                self.assertIsNone(preparation_blocker(raw))

    def test_standard_frame_removed_but_same_named_app_control_and_dialog_remain(self):
        result = scoped(desktop())
        texts = {n.get('text') for n in result['nodes']}
        self.assertNotIn('Window title', texts)
        self.assertTrue({'Actual app', 'Business control', 'Application dialog'} <= texts)
        business = next(n for n in result['nodes'] if n.get('text') == 'Business control')
        self.assertEqual((business['key'], business['match']), ('EnhanceCloseBtn', 'id'))
        exclusions = result['platform_chrome_exclusions']
        self.assertTrue(exclusions)
        self.assertTrue(all(e['rule'] == 'arkui-container-modal-v1' and e['path'].startswith('root/0/') for e in exclusions))

    def test_custom_title_keeps_its_business_text_and_controls(self):
        raw = desktop()
        title = raw['children'][0]['children'][0]['children'][0]['children'][0]
        title['children'].append(node('Button', 'workspace', 'Workspace', clickable=True))
        texts = {n.get('text') for n in scoped(raw)['nodes']}
        self.assertTrue({'Workspace', 'Window title', 'Business control'} <= texts)

    def test_custom_title_missing_id_or_lookalike_controls_are_preserved(self):
        for variant in ('missing-id','lookalike-controls'):
            with self.subTest(variant=variant):
                raw=desktop()
                modal=raw['children'][0]['children'][0]
                title=modal['children'][0]['children'][0]
                if variant=='missing-id':
                    title['children'].append(node('Text',None,'Custom app label'))
                else:
                    title['children'].append(copy.deepcopy(modal['children'][1]['children'][0]))
                result=scoped(raw)
                self.assertIn('Window title',{n.get('text') for n in result['nodes']})
                prefix='root/0/0/0/0'
                self.assertFalse(any(e['path'].startswith(prefix) for e in result['platform_chrome_exclusions']))
                self.assertTrue(any(n.get('path','').startswith(prefix+'/1') for n in result['nodes']))

    def test_unknown_or_nested_modal_and_missing_or_duplicate_content_stack_are_preserved(self):
        for variant in ('not-modal', 'nested', 'missing-stack', 'duplicate-stack'):
            with self.subTest(variant=variant):
                raw = desktop()
                modal = raw['children'][0]['children'][0]
                column = modal['children'][0]
                if variant == 'not-modal': modal['attributes']['type'] = 'ApplicationComponent'
                if variant == 'nested': raw['children'][0]['children'] = [node('Stack', children=[modal])]
                if variant == 'missing-stack': column['children'].pop()
                if variant == 'duplicate-stack': column['children'].append(copy.deepcopy(column['children'][1]))
                result = scoped(raw)
                self.assertIn('Window title', {n.get('text') for n in result['nodes']})
                self.assertEqual(result.get('platform_chrome_exclusions'), [])

    def test_other_application_window_popup_is_preserved(self):
        raw = desktop()
        raw['children'].append(node('root', children=[node('Text', 'popup', 'Separate app popup')],
                                    bundleName='org.sample.app', focused='false'))
        raw['children'].append(node('root', children=[node('Text', 'foreign', 'Other application')],
                                    bundleName='org.other.app', focused='false'))
        texts = {n.get('text') for n in scoped(raw)['nodes']}
        self.assertIn('Separate app popup', texts)
        self.assertNotIn('Other application', texts)
