"""Independent visual candidates never become deterministic device verdicts."""
import copy
import json
from pathlib import Path
from unittest.mock import patch

from tests.test_portal_consistency import DynamicPortalTests
from haprepair.evidence import import_haptest
from haprepair.native_scope import scope_application


def fixture_answer(handoff, *, findings=None, limitations=None):
    # Fixture content only; real model observations are never copied from native text.
    readings=[]
    for key,nodes in list(handoff['anchors'].items())[:3]:
        readings.append(dict(anchor=key,**{role:(nodes[role].get('text')
            if role in nodes and nodes[role].get('effective_visible') is True else None)
            for role in ('phone','tablet','2in1')}))
    return dict(readings=readings, findings=findings or [], limitations=limitations or [])


class VisualTests(DynamicPortalTests):
    def static_text_report(self, *, duplicate=(), missing=(), hidden=(), text='Standalone native paragraph'):
        from haprepair.consistency_discovery import compare_checkpoint, freeze_plan
        report=self.fixture(1);point=report['checkpoints'][0]
        for role,observation in point['observations'].items():
            evidence=self.directory/observation['evidence'];native=evidence.with_name('native.json')
            raw=json.loads(native.read_text(encoding='utf-8'));window=raw['children'][0]
            body=dict(attributes=dict(type='Text',text=text,bounds='[20,60][180,120]',
                                      enabled='true',visible='true',clickable='false'))
            if role not in missing:
                if role in hidden:
                    window['children'].append(dict(attributes=dict(type='Column',visible='false',
                        bounds='[0,0][200,300]',clickable='false'),children=[body]))
                else:window['children'].append(body)
                if role in duplicate:window['children'].append(copy.deepcopy(body))
            observation.update(scope_application(raw,import_haptest(raw,'fixture'),report['application']['bundle']))
            for path,value in ((native,raw),(evidence,observation)):
                path.write_text(json.dumps(value),encoding='utf-8')
                report['evidence_hashes'][path.relative_to(self.directory).as_posix()]=self.module()._sha(path)
        checks=compare_checkpoint(point['label'],point['observations'])
        report['checks']=point['checks']=checks;point['check_ids']=[c['id'] for c in checks]
        report['verdict']='failed' if any(c['status']=='failed' for c in checks) else 'passed'
        plan=json.loads((self.directory/'plan.json').read_text(encoding='utf-8'))
        plan['checkpoints'][0]['check_ids']=point['check_ids'];plan=freeze_plan(plan)
        (self.directory/'plan.json').write_text(json.dumps(plan),encoding='utf-8');report['plan_sha256']=plan['digest']
        path=self.directory/'report.json';path.write_text(json.dumps(report),encoding='utf-8')
        return path,'label:'+json.dumps(['Text',text,''],ensure_ascii=False)

    def test_long_static_content_uses_a_compact_identity_without_truncating_text(self):
        visual=self.module();text='这段实际正文必须完整保留。'*15
        path,_=self.static_text_report(text=text);handoff=visual.prepare(path,'entry')
        matches=[(key,nodes) for key,nodes in handoff['anchors'].items() if nodes.get('phone',{}).get('text')==text]
        self.assertEqual(len(matches),1);key,nodes=matches[0]
        self.assertLessEqual(len(key.encode('utf-8')),72,'Long content is duplicated inside every anchor enum')
        self.assertTrue(all(node['text']==text for node in nodes.values()))
        self.assertIn(key,handoff['response_schema']['properties']['findings']['items']['properties']['anchor']['enum'])

    def test_unique_static_text_is_grounded_without_becoming_a_click_target(self):
        visual=self.module();path,key=self.static_text_report();handoff=visual.prepare(path,'entry')
        self.assertIn(key,handoff['anchors'],'Static native content was lost from the model input')
        self.assertEqual(handoff['protocol_version'],'visual-input-v7')
        self.assertEqual(set(handoff['anchors'][key]),{'phone','tablet','2in1'})
        node=handoff['anchors'][key]['phone'];self.assertIs(node['clickable'],False)
        self.assertEqual(node['model_rect'],dict(x=.1,y=.2,width=.8,height=.2))
        self.assertIn(key,handoff['response_schema']['properties']['findings']['items']['properties']['anchor']['enum'])
        candidate=self.grounded_candidate(handoff,anchor=key,kind='control-occlusion',boxes={'phone':[.1,.2,.3,.1]})
        with self.assertRaises(ValueError):visual.parse(fixture_answer(handoff,findings=[candidate]),handoff)

    def test_static_text_repeated_on_any_role_is_not_fabricated_as_absent(self):
        visual=self.module()
        for role in ('phone','tablet','2in1'):
            with self.subTest(duplicate=role):
                path,key=self.static_text_report(duplicate=(role,));handoff=visual.prepare(path,'entry')
                self.assertEqual(handoff['protocol_version'],'visual-input-v7')
                self.assertNotIn(key,handoff['anchors'])

    def test_static_content_keeps_absent_roles_and_hidden_ancestors_explicit(self):
        visual=self.module();path,key=self.static_text_report(missing=('tablet',));handoff=visual.prepare(path,'entry')
        self.assertIn(key,handoff['anchors'],'Actual native content needs a grounded identity')
        self.assertEqual(set(handoff['anchors'][key]),{'phone','2in1'})
        candidate=self.grounded_candidate(handoff,anchor=key,kind='missing-content',affectedRoles=['tablet'],
                                          boxes={'tablet':[.1,.2,.3,.1]})
        parsed=visual.parse(fixture_answer(handoff,findings=[candidate]),handoff)
        self.assertTrue(parsed['requiresHumanReview']);self.assertEqual(parsed['status'],'needs_review')
        path,key=self.static_text_report(hidden=('phone',));handoff=visual.prepare(path,'entry')
        self.assertIs(handoff['anchors'][key]['phone']['effective_visible'],False)
        candidate=self.grounded_candidate(handoff,anchor=key,boxes={'phone':[.1,.2,.3,.1]})
        with self.assertRaises(ValueError):visual.parse(fixture_answer(handoff,findings=[candidate]),handoff)

    def test_legacy_v6_saved_reviews_still_recompute_and_unknown_versions_fail(self):
        from haprepair.portal_local_model import PortalLocalModel
        visual=self.module();path,key=self.static_text_report()
        try:handoff=visual.prepare(path,'entry',protocol_version='visual-input-v6')
        except TypeError as error:self.fail('Historical v6 must have an explicit recomputation path: '+str(error))
        self.assertNotIn(key,handoff['anchors']);self.assertEqual(handoff['protocol_version'],'visual-input-v6')
        model=PortalLocalModel();model.configure(dict(model='fixture',visionEnabled=True))
        raw=dict(done=True,message=dict(content=json.dumps(fixture_answer(handoff))))
        folder=self.root/'historical-v6'
        with patch.object(model,'_request',return_value=raw) as request:
            result=visual.invoke(model,handoff,folder);request.assert_called_once()
        self.assertEqual(result['protocol_version'],'visual-review-v6');visual.validate_saved(result,path,folder)
        with self.assertRaises(ValueError):visual.prepare(path,'entry',protocol_version='visual-input-unknown')

    def test_visual_schema_and_bounded_advisory_reply_do_not_relax_evidence_guards(self):
        visual=self.module();handoff=visual.prepare(self.report(),'entry')
        self.assertEqual(handoff['temperature'],0)
        schema=handoff['response_schema'];properties=schema['properties']
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(properties['findings']['maxItems'],3)
        item=properties['findings']['items']
        self.assertEqual(set(item['required']),{'kind','anchor','affectedRoles','description','boxes'})
        self.assertEqual(item['properties']['anchor']['enum'],sorted(handoff['anchors']))
        self.assertEqual(item['properties']['affectedRoles']['maxItems'],2)
        self.assertEqual(item['properties']['boxes']['properties']['phone']['minItems'],4)
        candidate=self.grounded_candidate(handoff)
        with self.assertRaises(ValueError):visual.parse(fixture_answer(handoff,findings=[candidate]*4,limitations=[]),handoff)
        with self.assertRaises(ValueError):visual.parse(fixture_answer(handoff,findings=[dict(candidate,description='x'*161)],limitations=[]),handoff)

    def test_prompt_projection_is_lossless_for_visual_fields_and_role_presence(self):
        visual=self.module();handoff=visual.prepare(self.report(),'entry')
        anchors=copy.deepcopy(handoff['anchors']);identity=next(iter(anchors))
        anchors[identity]['phone']['text']='different text, not inferred from another role'
        anchors[identity]['tablet']['effective_visible']=None
        anchors[identity]['tablet']['model_rect']=None
        del anchors[identity]['2in1']
        before=copy.deepcopy(anchors)
        projected=visual._prompt_anchors(anchors)
        fields=('type','text','description','visible','enabled','clickable','effective_visible')
        for key,roles in anchors.items():
            item=projected[key]
            self.assertEqual(set(item['by_role']),set(roles))
            for role,node in roles.items():
                restored=dict(item['shared'],**item['by_role'][role])
                rect=restored.pop('model_rect')
                self.assertEqual(restored,{k:node[k] for k in fields})
                self.assertEqual(rect,[node['model_rect'][k] for k in ('x','y','width','height')]
                                 if node['model_rect'] is not None else None)
        self.assertEqual(anchors,before)
        prompt=json.loads(handoff['messages'][-1]['content'])
        self.assertEqual(prompt['anchors'],visual._prompt_anchors(handoff['anchors']))
        self.assertLess(len(json.dumps(prompt['anchors'])),len(json.dumps(handoff['anchors'])))
        self.assertIn('rect',handoff['anchors'][identity]['phone'])

    def prepare_ancestor_visibility(self, states):
        report=self.fixture(1)
        for role,observation in report['checkpoints'][0]['observations'].items():
            evidence=self.directory/observation['evidence'];native=evidence.with_name('native.json')
            raw=json.loads(native.read_text(encoding='utf-8'))
            window=raw['children'][0];window['attributes']['visible']='true'
            attrs=dict(type='Column',enabled='true',visible=states.get(role,True))
            window['children']=[dict(attributes=attrs,children=window['children'])]
            observation.update(scope_application(raw,import_haptest(raw,'fixture'),report['application']['bundle']))
            for path,value in ((native,raw),(evidence,observation)):
                path.write_text(json.dumps(value),encoding='utf-8')
                report['evidence_hashes'][path.relative_to(self.directory).as_posix()]=self.module()._sha(path)
        path=self.directory/'report.json';path.write_text(json.dumps(report),encoding='utf-8')
        return self.module().prepare(path,'entry')

    def test_native_ancestor_visibility_is_required_for_targets_and_references(self):
        visual=self.module()
        for value in (False,None):
            with self.subTest(target=value):
                handoff=self.prepare_ancestor_visibility({'phone':value})
                candidate=self.grounded_candidate(handoff)
                self.assertIs(handoff['anchors'][candidate['anchor']]['phone']['visible'],True)
                with self.assertRaisesRegex(ValueError,'锚点'):
                    visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)
            with self.subTest(reference=value):
                handoff=self.prepare_ancestor_visibility({'tablet':value,'2in1':value})
                with self.assertRaisesRegex(ValueError,'对照'):
                    visual.parse(fixture_answer(handoff,findings=[self.grounded_candidate(handoff)],limitations=[]),handoff)

    def test_missing_content_distinguishes_hidden_from_unknown_ancestors(self):
        visual=self.module()
        handoff=self.prepare_ancestor_visibility({'phone':False})
        candidate=self.grounded_candidate(handoff,kind='missing-content')
        self.assertEqual(visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)['status'],'needs_review')
        handoff=self.prepare_ancestor_visibility({'phone':None})
        with self.assertRaisesRegex(ValueError,'锚点'):
            visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)

    def grounded_candidate(self, handoff, **changes):
        candidate=dict(kind='text-clipping',anchor=next(iter(handoff['anchors'])),affectedRoles=['phone'],
                       description='human must inspect the cited region',boxes={'phone':[0.1,0.02,0.2,0.04]})
        candidate.update(changes)
        return candidate

    def test_visual_anchor_preserves_actual_interactivity(self):
        handoff=self.module().prepare(self.report(),'entry')
        self.assertIs(handoff['anchors']['id:content-0']['phone']['clickable'],False)

    def test_visible_candidates_require_target_role_anchor_and_overlapping_box(self):
        visual=self.module();handoff=visual.prepare(self.report(),'entry')
        candidate=self.grounded_candidate(handoff);key=candidate['anchor']
        for kind in ('text-clipping','unreadable-content','control-occlusion'):
            for invalid in ('absent','hidden','unknown','offscreen','zero','invalid','nonfinite','wrong-box','edge-only'):
                with self.subTest(kind=kind,invalid=invalid):
                    changed=copy.deepcopy(handoff);item=copy.deepcopy(candidate);item['kind']=kind
                    target=changed['anchors'][key]['phone'];target['clickable']=True
                    for role in ('tablet','2in1'):changed['anchors'][key][role]['clickable']=True
                    if invalid=='absent':del changed['anchors'][key]['phone']
                    elif invalid=='hidden':target['visible']=False
                    elif invalid=='unknown':target['visible']=None
                    elif invalid=='offscreen':target['model_rect']['y']=1.2
                    elif invalid=='zero':target['model_rect']['height']=0
                    elif invalid=='invalid':target['model_rect']=None
                    elif invalid=='nonfinite':target['model_rect']['x']=float('nan')
                    elif invalid=='wrong-box':item['boxes']['phone']=[0.6,0.5,0.1,0.1]
                    else:item['boxes']['phone']=[0.1,0.1,0.2,0.1]
                    with self.assertRaisesRegex(ValueError,'锚点|交集'):
                        visual.parse(fixture_answer(changed,findings=[item],limitations=[]),changed)

    def test_candidates_require_a_visible_unaffected_reference(self):
        visual=self.module();handoff=visual.prepare(self.report(),'entry');candidate=self.grounded_candidate(handoff)
        for invalid in ('absent','hidden','unknown','offscreen','invalid'):
            with self.subTest(invalid=invalid):
                changed=copy.deepcopy(handoff);anchors=changed['anchors'][candidate['anchor']]
                for role in ('tablet','2in1'):
                    if invalid=='absent':del anchors[role]
                    elif invalid=='hidden':anchors[role]['visible']=False
                    elif invalid=='unknown':anchors[role]['visible']=None
                    elif invalid=='offscreen':anchors[role]['model_rect']['x']=2
                    else:anchors[role]['model_rect']=None
                with self.assertRaisesRegex(ValueError,'对照'):
                    visual.parse(fixture_answer(changed,findings=[candidate],limitations=[]),changed)

    def test_control_occlusion_requires_native_interactivity(self):
        visual=self.module();handoff=visual.prepare(self.report(),'entry')
        candidate=self.grounded_candidate(handoff,kind='control-occlusion');anchors=handoff['anchors'][candidate['anchor']]
        for value in (False,None,'true',1):
            with self.subTest(clickable=value):
                for node in anchors.values():node['clickable']=value
                with self.assertRaisesRegex(ValueError,'交互|对照'):
                    visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)
        for node in anchors.values():node['clickable']=True
        self.assertEqual(visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)['status'],'needs_review')

    def test_missing_content_can_be_absent_but_needs_visible_reference(self):
        visual=self.module();handoff=visual.prepare(self.report(),'entry')
        candidate=self.grounded_candidate(handoff,kind='missing-content');anchors=handoff['anchors'][candidate['anchor']]
        del anchors['phone']
        self.assertEqual(visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)['status'],'needs_review')
        for node in anchors.values():node['visible']=False
        with self.assertRaisesRegex(ValueError,'对照'):
            visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)

    def test_all_affected_roles_are_checked_and_partial_viewport_anchor_can_overlap(self):
        visual=self.module();handoff=visual.prepare(self.report(),'entry')
        candidate=self.grounded_candidate(handoff,affectedRoles=['phone','tablet'],
                                         boxes={'phone':[0.1,0.02,0.2,0.04],'tablet':[0.1,0.02,0.2,0.04]})
        anchors=handoff['anchors'][candidate['anchor']]
        anchors['phone']['model_rect']['x']=-0.1
        self.assertEqual(visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)['status'],'needs_review')
        anchors['tablet']['visible']=False
        with self.assertRaisesRegex(ValueError,'锚点'):
            visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)

    def test_native_top_anchor_is_not_flipped_again_for_upright_model_input(self):
        report=self.fixture(2)
        for observation in report['checkpoints'][0]['observations'].values():
            evidence=self.directory/observation['evidence'];native=evidence.with_name('native.json')
            raw=json.loads(native.read_text(encoding='utf-8'))
            raw['children'][0]['children'][0]['attributes']['bounds']='[20,30][120,60]'
            observation.update(scope_application(raw,import_haptest(raw,'fixture'),report['application']['bundle']))
            for path,value in ((native,raw),(evidence,observation)):
                path.write_text(json.dumps(value),encoding='utf-8')
                report['evidence_hashes'][path.relative_to(self.directory).as_posix()]=self.module()._sha(path)
        path=self.directory/'report.json';path.write_text(json.dumps(report),encoding='utf-8')
        handoff=self.module().prepare(path,'entry')
        anchor=handoff['anchors']['id:content-0']['phone']
        self.assertEqual(anchor['model_rect'],dict(x=0.1,y=0.1,width=0.5,height=0.1))
        self.assertEqual(anchor['rect']['y'],30)

    def test_viewport_screenshot_size_mismatch_refuses_model_coordinates(self):
        from PIL import Image
        report=self.fixture(1);image=self.directory/'phone/native.png'
        Image.new('RGB',(3,2)).save(image)
        report['evidence_hashes']['phone/native.png']=self.module()._sha(image)
        path=self.directory/'report.json';path.write_text(json.dumps(report),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'视口与截图尺寸'):
            self.module().prepare(path,'entry')

    def test_model_input_is_upright_but_candidates_remain_in_raw_coordinates(self):
        visual=self.module();handoff=visual.prepare(self.report(),'entry')
        self.assertEqual(handoff['protocol_version'],'visual-input-v7')
        self.assertEqual(handoff['reply_tokens'],1024)
        self.assertTrue(all(image['input_transform']=='flipY' for image in handoff['images']))
        candidate=dict(kind='text-clipping',anchor=next(iter(handoff['anchors'])),affectedRoles=['phone'],
            description='fixture',boxes={'phone':[0.1,0.02,0.2,0.04]})
        original=copy.deepcopy(candidate)
        result=visual.parse(fixture_answer(handoff,findings=[candidate],limitations=[]),handoff)
        box=result['findings'][0]['boxes']['phone']
        for actual,expected in zip(box,[0.1,0.94,0.2,0.04]):self.assertAlmostEqual(actual,expected)
        self.assertEqual(candidate,original)

    def test_saved_review_rejects_a_changed_actual_image_request(self):
        from haprepair.portal_local_model import PortalLocalModel
        visual=self.module();path=self.report();handoff=visual.prepare(path,'entry')
        model=PortalLocalModel();model.configure(dict(model='fixture',visionEnabled=True))
        raw={'done':True,'message':{'content':json.dumps(fixture_answer(handoff,findings=[],limitations=[]))}}
        directory=self.root/'request-binding'
        with patch.object(model,'_request',return_value=raw):result=visual.invoke(model,handoff,directory)
        visual.validate_saved(result,path,directory)
        forged=copy.deepcopy(result);forged['readings'][0]['phone']='invented visible text'
        with self.assertRaises(ValueError):visual.validate_saved(forged,path,directory)
        request=json.loads((directory/'request.json').read_text(encoding='utf-8'))
        original_request=copy.deepcopy(request)
        request['messages'][-1]['images'][0]='invented-input'
        (directory/'request.json').write_text(json.dumps(request),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'实际视觉请求'):
            visual.validate_saved(result,path,directory)
        (directory/'request.json').write_text(json.dumps(original_request),encoding='utf-8')
        invocation=json.loads((directory/'invocation.json').read_text(encoding='utf-8'))
        for missing in ('requestedModel','protocol','visionEnabled'):
            with self.subTest(missing=missing):
                changed=copy.deepcopy(invocation);changed.pop(missing)
                (directory/'invocation.json').write_text(json.dumps(changed),encoding='utf-8')
                with self.assertRaisesRegex(ValueError,'实际视觉请求'):
                    visual.validate_saved(result,path,directory)

    def report(self):
        report=self.fixture(2)
        path=self.directory/'report.json'
        path.write_text(json.dumps(report),encoding='utf-8')
        return path

    def module(self):
        from haprepair import visual_consistency
        return visual_consistency

    def test_prepare_binds_three_real_images_and_refuses_recorded_or_stale(self):
        visual=self.module(); path=self.report()
        handoff=visual.prepare(path,'entry')
        self.assertEqual([image['role'] for image in handoff['images']],['phone','tablet','2in1'])
        self.assertTrue(handoff['anchors'])
        original=json.loads(path.read_text('utf-8')); original['origin']='recorded-native-replay'
        path.write_text(json.dumps(original),encoding='utf-8')
        with self.assertRaises(ValueError): visual.prepare(path,'entry')

    def test_candidates_require_observed_anchor_roles_and_in_image_boxes(self):
        visual=self.module(); handoff=visual.prepare(self.report(),'entry')
        anchor=next(iter(handoff['anchors']))
        candidate=dict(kind='text-clipping',anchor=anchor,affectedRoles=['phone'],description='visible candidate',
                       boxes={'phone':[0.1,0.02,0.2,0.04]})
        parsed=visual.parse(fixture_answer(handoff,findings=[candidate],limitations=['candidate needs human review']),handoff)
        self.assertEqual(parsed['status'],'needs_review'); self.assertNotIn('verdict',parsed)
        for mutate in (lambda c:c.update(anchor='invented'),lambda c:c.update(affectedRoles=['phone','tablet','2in1']),
                       lambda c:c['boxes'].update(phone=[0.8,0.2,0.5,0.4]),lambda c:c.update(kind='business-failure')):
            changed=copy.deepcopy(candidate); mutate(changed)
            with self.assertRaises(ValueError): visual.parse(fixture_answer(handoff,findings=[changed],limitations=[]),handoff)
        result=visual.parse(fixture_answer(handoff,findings=[],limitations=[]),handoff)
        self.assertEqual(result['status'],'no_candidate_observed')

    def test_rejected_visual_reply_keeps_reported_usage_and_never_publishes_result(self):
        from haprepair.portal_relay_model import PortalRelayModel
        visual=self.module();handoff=visual.prepare(self.report(),'entry')
        model=PortalRelayModel();model.configure({'apiKey':'TEST-ONLY-KEY','visionEnabled':True})
        usage={'prompt_tokens':5846,'completion_tokens':1024,'total_tokens':6870}
        invalid_candidate=self.grounded_candidate(handoff,anchor='not-an-observed-anchor')
        replies=[('length','analysis only'),('stop','not JSON'),('stop',' \n'),
                 ('stop',json.dumps(fixture_answer(handoff,findings=[invalid_candidate])))]
        for index,(reason,content) in enumerate(replies):
            with self.subTest(reason=reason,content=content):
                raw={'id':'visual-response-fixture','model':'reported-fixture','usage':usage,
                     'choices':[{'finish_reason':reason,'message':{'content':content}}]}
                folder=self.root/f'rejected-visual-{index}'
                with patch.object(model,'_request',return_value=raw) as request:
                    with self.assertRaises(ValueError):visual.invoke(model,handoff,folder)
                    request.assert_called_once()
                invocation=json.loads((folder/'invocation.json').read_text(encoding='utf-8'))
                self.assertEqual(invocation.get('usage'),usage)
                self.assertEqual(invocation.get('model'),'reported-fixture')
                self.assertEqual(invocation.get('requestedModel'),'DeepSeek-V4.1-Flash')
                self.assertEqual(invocation.get('responseId'),'visual-response-fixture')
                self.assertEqual(invocation.get('finishReason'),reason)
                self.assertIs(invocation.get('responseReceived'),True)
                self.assertEqual(invocation.get('responseChannels'),dict(contentChars=len(content),reasoningChars=None,
                    contentBlank=not content.strip(),contentReasoningIdentical=False))
                self.assertEqual(invocation['status'],'error');self.assertFalse((folder/'result.json').exists())
                self.assertEqual(json.loads((folder/'response.json').read_text(encoding='utf-8')),raw)

    def test_invoke_is_explicit_vision_only_and_result_is_recomputed_on_read(self):
        from haprepair.portal_local_model import PortalLocalModel
        visual=self.module(); path=self.report(); handoff=visual.prepare(path,'entry')
        model=PortalLocalModel(); model.configure({'model':'fixture'})
        with patch.object(model,'_request') as request:
            with self.assertRaises(ValueError): visual.invoke(model,handoff,self.root/'no-vision')
            request.assert_not_called()
        model.configure({'visionEnabled':True})
        reply={'done':True,'model':'underlying-weight-file','message':{'content':json.dumps(fixture_answer(handoff,findings=[],limitations=['fixture only']))}}
        folder=self.root/'review'
        with patch.object(model,'_request',return_value=reply) as request:
            result=visual.invoke(model,handoff,folder)
        request.assert_called_once()
        visual.validate_saved(result,path,folder)
        result['findings']=[{'invented':True}]
        with self.assertRaises(ValueError): visual.validate_saved(result,path,folder)
        (self.directory/'phone/native.png').write_bytes(b'changed')
        with self.assertRaises(ValueError): visual.prepare(path,'entry')

    def test_real_loopback_vision_protocol_has_three_images_and_no_patch(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from haprepair.portal_local_model import PortalLocalModel
        calls=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                calls.append(body)
                raw=json.dumps({'done':True,'message':{'content':json.dumps(fixture_answer(handoff,findings=[],limitations=['fixture only']))}}).encode()
                self.send_response(200); self.end_headers(); self.wfile.write(raw)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        model=PortalLocalModel(); model.configure(dict(model='fixture',visionEnabled=True,
            endpoint=f'http://127.0.0.1:{server.server_port}/api/chat'))
        visual=self.module(); handoff=visual.prepare(self.report(),'entry')
        result=visual.invoke(model,handoff,self.root/'http-review')
        self.assertEqual(len(calls),1)
        self.assertEqual(len(calls[0]['messages'][-1]['images']),3)
        self.assertEqual(result['status'],'no_candidate_observed')
        self.assertNotIn('edits',result)

    def published_visual(self):
        from unittest.mock import MagicMock
        from haprepair.portal_jobs import PortalJobs, sha
        from haprepair.portal_local_model import PortalLocalModel
        visual=self.module(); path=self.report()
        model=PortalLocalModel(); model.configure({'model':'fixture','visionEnabled':True})
        jobs=PortalJobs(self.root/'state',model=MagicMock(),local_model=model)
        run=jobs.new_run({'id':'p','name':'fixture'},testMode='three-device-consistency')
        run.update(output=str(self.directory.parent),phase='awaiting_review',isActive=False,reportSha256=sha(path))
        review_id='v'+'a'*16
        folder=self.directory.parent/'consistency-visual'/review_id
        handoff=visual.prepare(path,'entry')
        reply={'done':True,'message':{'content':json.dumps(fixture_answer(handoff,findings=[],limitations=[]))}}
        with patch.object(model,'_request',return_value=reply):
            result=visual.invoke(model,handoff,folder)
        run['visualReviews']=[dict(id=review_id,phase='completed',checkpointId='entry',reportSha256=sha(path))]
        route=jobs.visual_values(run)['visualReviews'][0]['resultUrl']
        return jobs,run,route,result

    def test_published_result_handler_revalidates_current_evidence_without_sockets(self):
        import io
        from types import SimpleNamespace
        from haprepair.testing_portal import PortalHandler
        jobs,run,route,result=self.published_visual()
        def get(path):
            handler=PortalHandler.__new__(PortalHandler)
            handler.server=SimpleNamespace(server_port=61997,jobs=jobs)
            handler.headers={'Host':'127.0.0.1:61997'}
            handler.path=path; handler.request_version='HTTP/1.1'; handler.requestline='GET '+path+' HTTP/1.1'
            handler.command='GET'; handler.wfile=io.BytesIO()
            handler.do_GET()
            head,body=handler.wfile.getvalue().split(b'\r\n\r\n',1)
            return int(head.split(b' ')[1]),json.loads(body)
        self.assertEqual(get(route),(200,result))
        review_id=run['visualReviews'][0]['id']
        for invalid in (route.replace(review_id,'v'+'b'*16),'/history/original/consistency-visual/'+review_id+'/result.json'):
            self.assertEqual(get(invalid)[0],404)
        run['visualReviews'][0]['phase']='running'
        self.assertEqual(get(route)[0],404)
        run['visualReviews'][0]['phase']='completed'
        (self.directory/'phone/native.png').write_bytes(b'changed')
        self.assertEqual(get(route)[0],409)

    def test_published_result_http_link_revalidates_current_evidence(self):
        import threading
        from urllib.request import urlopen
        from urllib.error import HTTPError
        from haprepair.testing_portal import PortalServer
        jobs,run,route,result=self.published_visual()
        review_id=run['visualReviews'][0]['id']
        server=PortalServer(('127.0.0.1',0),jobs)
        worker=threading.Thread(target=server.serve_forever,daemon=True); worker.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        url=f'http://127.0.0.1:{server.server_port}'
        with urlopen(url+route,timeout=3) as response:
            self.assertEqual(json.load(response),result)
        for invalid in (route.replace(review_id,'v'+'b'*16), '/history/original/consistency-visual/'+review_id+'/result.json'):
            with self.assertRaises(HTTPError) as caught: urlopen(url+invalid,timeout=3)
            self.assertEqual(caught.exception.code,404)
        run['visualReviews'][0]['phase']='running'
        with self.assertRaises(HTTPError) as caught: urlopen(url+route,timeout=3)
        self.assertEqual(caught.exception.code,404)
        run['visualReviews'][0]['phase']='completed'
        (self.directory/'phone/native.png').write_bytes(b'changed')
        with self.assertRaises(HTTPError) as caught: urlopen(url+route,timeout=3)
        self.assertEqual(caught.exception.code,409)
