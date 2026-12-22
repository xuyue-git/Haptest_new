from pathlib import Path
import tempfile
import unittest

from haprepair.diagnosis import diagnose, validate_inspection
from haprepair.repair import build_prompt, inspection_schema


class DiagnosisTests(unittest.TestCase):
    def test_localized_prompt_keeps_healthy_target_viewport_constraints(self):
        import json
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'style.css').write_text('.screen {width:500px}',encoding='utf-8')
            issue={'kind':'horizontal-overflow','node':'screen','rect':{'x':0,'y':0,'width':500,'height':100},
                   'matched_rules':[{'stylesheet':'style.css','selector':'.screen','declarations':'width:500px'}]}
            report={'scenario':'test','targets':{
                'wide':{'analysis':{'viewport':{'width':376,'height':743},'issues':[issue]}},
                'healthy-narrow':{'analysis':{'viewport':{'width':301,'height':743},'issues':[]}}}}
            prompt=build_prompt(root,['style.css'],report,'source-and-diagnosis')
            payload=json.loads(prompt['messages'][1]['content'])
            self.assertEqual(payload['measured_viewports'],{'wide':{'width':376,'height':743},
                                                          'healthy-narrow':{'width':301,'height':743}})
            self.assertEqual(payload['smallest_viewport_width'],301)
            self.assertEqual(len(payload['diagnosis']['findings']),1)
            control=json.loads(build_prompt(root,['style.css'],report,'source-only')['messages'][1]['content'])
            self.assertNotIn('measured_viewports',control,'Source-only controls must not receive runtime measurements')

    def test_generated_stylesheet_copy_is_not_a_second_source_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'target/classes').mkdir(parents=True)
            for name in ('harmony.css','target/classes/harmony.css'):
                (root/name).write_text('.app {min-width:500px;}',encoding='utf-8')
            issue={'kind':'horizontal-overflow','node':'screen','rect':{'x':0,'y':0,'width':500,'height':100},
                   'matched_rules':[{'stylesheet':'harmony.css','selector':'.app','declarations':'min-width:500px;'}]}
            report={'scenario':'test','viewports':[{'viewport':{'width':376,'height':743},'issues':[issue]}]}
            self.assertEqual(diagnose(report,root)['findings'][0]['source_candidates'][0]['path'],'harmony.css')

    def test_inspection_schema_binds_identity_and_candidate_pairs(self):
        schema=inspection_schema([{'id':'one','kind':'horizontal-overflow','observed_node':'screen',
                                  'source_candidates':[{'path':'a.css','line':2},{'path':'b.css','line':5}]}])
        self.assertEqual(schema['minItems'],1)
        self.assertEqual(schema['maxItems'],1)
        variants=schema['items']['anyOf']
        self.assertEqual([(item['properties']['path']['const'],item['properties']['line']['const'])
                          for item in variants],[('a.css',2),('b.css',5)])
        self.assertEqual(variants[0]['properties']['node'],{'const':'screen'})

    def test_repeated_global_rules_do_not_displace_effective_ancestor_min_width(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'index.html').write_text('<style>* {margin:0; padding:0;} .app {width:375px;}</style>',encoding='utf-8')
            (root/'harmony.css').write_text('.app {width:100%; min-width:500px;}',encoding='utf-8')
            universal={'stylesheet':'index.html','selector':'*','declarations':'margin:0; padding:0;'}
            ancestors=[{'selector':'div','computed_style':{'width':'500px','min-width':'500px'},
                        'matched_rules':[universal,{'stylesheet':'index.html','selector':'.app','declarations':'width:375px;'},
                                         {'stylesheet':'harmony.css','selector':'.app','declarations':'width:100%; min-width:500px;'}]}]
            ancestors += [{'selector':'body','matched_rules':[universal]} for _ in range(4)]
            issue={'kind':'horizontal-overflow','node':'screen','rect':{'x':0,'y':0,'width':500,'height':100},
                   'matched_rules':[universal], 'ancestor_evidence':ancestors}
            report={'scenario':'test','viewports':[{'viewport':{'width':376,'height':743},'issues':[issue]}]}
            candidates=diagnose(report,root)['findings'][0]['source_candidates']
            self.assertEqual(candidates[0]['path'],'harmony.css')
            self.assertIn('min-width',candidates[0]['computed_agreement'])
            prompt=build_prompt(root,['harmony.css'],report,'source-and-diagnosis')
            import json
            supplied=json.loads(prompt['messages'][1]['content'])['diagnosis']['findings'][0]['source_candidates']
            self.assertEqual({candidate['path'] for candidate in supplied},{'harmony.css'})

    def test_overflow_can_locate_matching_ancestor_rule(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'faults.css').write_text('@media (max-width: 480px) { .container { min-width: 600px; } }',encoding='utf-8')
            issue={'kind':'horizontal-overflow','node':'loginBtn',
                   'rect':{'x':50,'y':350,'width':600,'height':45},'matched_rules':[],
                   'ancestor_evidence':[{'selector':'body > div:nth-of-type(1)',
                       'rect':{'x':50,'y':50,'width':660,'height':500},
                       'computed_style':{'width':'600px','min-width':'600px'},
                       'matched_rules':[{'stylesheet':'faults.css','selector':'.container',
                           'declarations':'min-width: 600px;','conditions':['(max-width: 480px)']}]}]}
            report={'scenario':'login','viewports':[{'viewport':{'width':390,'height':844},'issues':[issue]}]}
            finding=diagnose(report,root)['findings'][0]
            self.assertEqual(finding['source_candidates'][0]['path'],'faults.css')
            self.assertEqual(finding['source_candidates'][0]['role'],'ancestor-1')
            self.assertEqual(finding['boundary']['ancestor_chain'][0]['computed_min_width'],'600px')

    def test_commented_css_rule_is_not_cited_as_active_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'style.css').write_text('/* .dashboard { width: 600px; } */\n.dashboard { width: 600px; }\n',encoding='utf-8')
            issue={'kind':'horizontal-overflow','node':'dashboard','rect':{'x':0,'y':0,'width':600,'height':100},
                   'matched_rules':[{'stylesheet':'style.css','selector':'.dashboard','declarations':'width: 600px;','conditions':[]}]}
            report={'scenario':'comment','viewports':[{'viewport':{'width':390,'height':844},'issues':[issue]}]}
            self.assertEqual(diagnose(report,root)['findings'][0]['source_candidates'][0]['line'],2)

    def test_duplicate_stylesheet_basename_is_not_falsely_grounded(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'b').mkdir()
            for path in (root/'style.css',root/'b'/'style.css'):
                path.write_text('.dashboard { width: 600px; }',encoding='utf-8')
            issue={'kind':'horizontal-overflow','node':'dashboard','rect':{'x':0,'y':0,'width':600,'height':100},
                   'matched_rules':[{'stylesheet':'style.css','selector':'.dashboard','declarations':'width: 600px;','conditions':[]}]}
            report={'scenario':'ambiguous','viewports':[{'viewport':{'width':390,'height':844},'issues':[issue]}]}
            self.assertEqual(diagnose(report,root)['findings'][0]['source_candidates'],[])

    def test_groups_overflow_symptoms_and_grounds_active_media_rule(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'style.css').write_text('.dashboard { width: min(100%, 720px); }\n@media (max-width: 480px) {\n  .dashboard { width: 600px; }\n}\n', encoding='utf-8')
            issue = {'kind':'horizontal-overflow','node':'dashboard','rect':{'x':0,'y':0,'width':600,'height':700},
                     'computed_style':{'width':'600px'},'matched_rules':[
                         {'stylesheet':'style.css','selector':'.dashboard','declarations':'width: min(100%, 720px);','conditions':[]},
                         {'stylesheet':'style.css','selector':'.dashboard','declarations':'width: 600px;','conditions':['(max-width: 480px)']}]}
            child = {'kind':'horizontal-overflow','node':'status','rect':{'x':24,'y':500,'width':552,'height':40},'matched_rules':[]}
            report={'scenario':'overflow','viewports':[{'viewport':{'width':390,'height':844},'issues':[issue,child]},
                                                    {'viewport':{'width':820,'height':900},'issues':[]}]}
            result=diagnose(report,root)
            self.assertEqual(len(result['findings']),1)
            finding=result['findings'][0]
            self.assertEqual(finding['other_observed_nodes'],['status'])
            self.assertEqual(finding['source_candidates'][0]['line'],3)
            self.assertEqual(finding['source_candidates'][0]['source_rule'],'.dashboard { width: 600px; }')
            self.assertEqual(finding['source_candidates'][0]['role'],'observed-element')
            self.assertEqual(finding['source_candidates'][0]['conditions'],['(max-width: 480px)'])
            self.assertEqual(finding['source_candidates'][0]['causality'],'hypothesis')
            self.assertEqual(finding['boundary']['right_exceeds_viewport_by'],210)
            prompt=build_prompt(root,['style.css'],report,'source-and-diagnosis')
            self.assertIn('diagnosis',prompt['messages'][1]['content'])
            self.assertIn('.dashboard { width: 600px; }',prompt['messages'][1]['content'])
            self.assertIn('source_rule verbatim',prompt['messages'][0]['content'])
            self.assertIn('cascade',prompt['messages'][0]['content'])

    def test_occlusion_locates_blocker_and_preserves_unknown_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'style.css').write_text('.save { bottom: 70px; }\n.promo { bottom: 70px; z-index: 10; }\n',encoding='utf-8')
            issue={'kind':'occlusion','node':'save','rect':{'x':24,'y':718,'width':342,'height':56},
                   'occluder_evidence':{'selector':'#promo','matched_rules':[
                       {'stylesheet':'style.css','selector':'.promo','declarations':'bottom: 70px; z-index: 10;','conditions':[]}]},
                   'matched_rules':[{'stylesheet':'style.css','selector':'.save','declarations':'bottom: 70px;','conditions':[]}]}
            report={'scenario':'blocked','viewports':[{'viewport':{'width':390,'height':844},'issues':[issue]}]}
            finding=diagnose(report,root)['findings'][0]
            self.assertEqual({c['role'] for c in finding['source_candidates']},{'observed-element','hit-test-blocker'})
            self.assertEqual(finding['boundary']['occluder'],'#promo')
            self.assertIn('native-overlay-occlusion',diagnose(report,root)['unverified'])

    def test_model_inspection_must_cite_observed_node_and_candidate_line(self):
        card={'findings':[{'id':'0:horizontal-overflow:dashboard','kind':'horizontal-overflow','observed_node':'dashboard',
                           'source_candidates':[{'path':'style.css','line':24}]}]}
        good={'edits':[{'path':'style.css','old':'x','new':'y'}],
              'inspection':[{'id':'0:horizontal-overflow:dashboard','kind':'horizontal-overflow','node':'dashboard','path':'style.css','line':24,
                             'hypothesis':'The narrow rule sets a fixed width.',
                             'alternative':'A parent min-width could also contribute.',
                             'regression_check':'Recheck both widths and save interaction.'}]}
        validate_inspection(good,card)
        validate_inspection(dict(good,inspection=[dict(good['inspection'][0],node='#dashboard')]),card)
        with self.assertRaises(ValueError):
            validate_inspection(dict(good,inspection=[dict(good['inspection'][0],node='body > header')]),card)
        with self.assertRaises(ValueError):
            validate_inspection(dict(good,inspection=[dict(good['inspection'][0],line=3)]),card)
        with self.assertRaises(ValueError):
            validate_inspection(dict(good,inspection=[]),card)

    def test_edit_must_touch_the_source_rule_cited_by_inspection(self):
        card={'findings':[{'id':'0:text-clipping:meal-name','kind':'text-clipping','observed_node':'meal-name',
                           'source_candidates':[{'path':'style.css','line':25,
                                                 'source_rule':'.meal-name { width: 150px; overflow: hidden; }'}]}]}
        inspection=[{'id':'0:text-clipping:meal-name','kind':'text-clipping','node':'#meal-name',
                     'path':'style.css','line':25,'hypothesis':'Narrow width clips text.',
                     'alternative':'Truncation may be intentional.','regression_check':'Recheck both viewports.'}]
        wrong={'inspection':inspection,'edits':[{'path':'style.css','old':'.meal-name { font-size: 18px; }',
                                                'new':'.meal-name { font-size: 16px; }'}]}
        with self.assertRaisesRegex(ValueError,'cited source rule'):
            validate_inspection(wrong,card)
        right={'inspection':inspection,'edits':[{'path':'style.css',
                                                'old':'.meal-name { width: 150px; overflow: hidden; }',
                                                'new':'.meal-name { max-width: 100%; overflow: visible; }'}]}
        validate_inspection(right,card)

    def test_same_node_in_two_targets_has_distinct_inspection_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'style.css').write_text('.dashboard { width: 600px; }',encoding='utf-8')
            issue={'kind':'horizontal-overflow','node':'dashboard','rect':{'x':0,'y':0,'width':600,'height':100},
                   'matched_rules':[{'stylesheet':'style.css','selector':'.dashboard','declarations':'width: 600px;','conditions':[]}]}
            analysis={'viewport':{'width':390,'height':844},'issues':[issue]}
            report={'scenario':'multi','targets':{'android':{'analysis':analysis},'harmony':{'analysis':analysis}}}
            card=diagnose(report,root)
            self.assertEqual(len({f['id'] for f in card['findings']}),2)


if __name__ == '__main__':
    unittest.main()
