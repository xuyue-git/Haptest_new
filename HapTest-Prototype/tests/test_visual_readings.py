"""A model's own visual observations must not disappear into an empty verdict."""
import copy
import unittest

from haprepair import visual_consistency as visual


class ReadingGuards(unittest.TestCase):
    def handoff(self):
        node = dict(text='Current budget status', visible=True, effective_visible=True,
                    clickable=False, model_rect=dict(x=0.1,y=0.1,width=0.6,height=0.1))
        return dict(checkpoint_id='actual-checkpoint', images=[],
                    anchors={'id:label':{role:copy.deepcopy(node) for role in visual.ROLES}})

    def answer(self, **values):
        reading = dict(anchor='id:label', phone='Current budget status',
                       tablet='Current budget status', **{'2in1':'Current budget status'})
        reading.update(values)
        return dict(readings=[reading], findings=[], limitations=[])

    def candidate(self):
        return dict(kind='text-clipping',anchor='id:label',affectedRoles=['phone'],
                    description='Visible phone prefix differs from the full text on tablet and 2in1.',
                    boxes={'phone':[0.1,0.1,0.3,0.1]})

    def test_unexplained_difference_is_not_an_empty_visual_review(self):
        answer=self.answer(**{'2in1':'Current'})
        with self.assertRaisesRegex(ValueError,'未解释'):
            visual.parse(answer,self.handoff())
        answer['limitations']=['The other layout may be intentional; no candidate reported.']
        with self.assertRaisesRegex(ValueError,'未解释'):
            visual.parse(answer,self.handoff())

    def test_candidate_does_not_hide_another_unexplained_role(self):
        answer=self.answer(phone='Current')
        answer['findings']=[self.candidate()]
        result=visual.parse(answer,self.handoff())
        self.assertEqual(result['status'],'needs_review')
        self.assertTrue(result['requiresHumanReview'])
        self.assertEqual(result['readings'],answer['readings'])
        answer['readings'][0]['2in1']='Current budget'
        with self.assertRaisesRegex(ValueError,'未解释'):
            visual.parse(answer,self.handoff())

    def test_equal_readings_ignore_wrapping_but_do_not_prove_full_coverage(self):
        answer=self.answer(phone='Current\nbudget status')
        before=copy.deepcopy(answer)
        result=visual.parse(answer,self.handoff())
        self.assertEqual(result['status'],'no_candidate_observed')
        self.assertTrue(result['requiresHumanReview'])
        self.assertNotIn('verdict',result)
        self.assertEqual(result['readings'],answer['readings'])
        self.assertEqual(answer,before)
        # A common truncation is not a cross-role difference.
        common=self.answer(phone='Current',tablet='Current',**{'2in1':'Current'})
        self.assertEqual(visual.parse(common,self.handoff())['findings'],[])

    def test_schema_uses_actual_visible_text_and_requires_observations(self):
        handoff=self.handoff()
        handoff['anchors']['id:icon']={r:dict(n,text='') for r,n in handoff['anchors']['id:label'].items()}
        handoff['anchors']['id:hidden']={r:dict(n,visible=False,effective_visible=False) for r,n in handoff['anchors']['id:label'].items()}
        handoff['anchors']['id:long']={r:dict(n,text='x'*81) for r,n in handoff['anchors']['id:label'].items()}
        schema=visual._reply_schema(handoff['anchors'])
        self.assertEqual(schema['required'],['readings','findings','limitations'])
        reading=schema['properties']['readings']
        self.assertEqual((reading['minItems'],reading['maxItems']),(1,3))
        self.assertEqual(reading['items']['properties']['anchor']['enum'],['id:label'])
        self.assertEqual(set(reading['items']['required']),{'anchor','phone','tablet','2in1'})
        empty=dict(handoff,anchors={'id:icon':handoff['anchors']['id:icon']})
        self.assertEqual(visual._reply_schema(empty['anchors'])['properties']['readings']['maxItems'],0)
        self.assertEqual(visual.parse(dict(readings=[],findings=[],limitations=[]),empty)['findings'],[])

    def test_missing_unknown_or_malformed_observations_cannot_look_complete(self):
        answer=self.answer();reading=answer['readings'][0]
        variants=[None, [], [reading]*4, [reading,reading],
                  [dict(reading,anchor='invented')],
                  [{k:v for k,v in reading.items() if k!='tablet'}],
                  [dict(reading,extra='unexpected')], [dict(reading,phone=True)],
                  [dict(reading,phone='x'*81)],
                  [dict(reading,phone=None,tablet=None,**{'2in1':None})]]
        for value in variants:
            with self.subTest(value=value), self.assertRaises(ValueError):
                visual.parse(dict(answer,readings=value),self.handoff())
        with self.assertRaises(ValueError):
            visual.parse(dict(findings=[],limitations=[]),self.handoff())

    def test_split_candidates_cannot_disguise_a_shared_three_role_defect(self):
        answer=self.answer(phone='Current',tablet='Current',**{'2in1':'Current'})
        for role in visual.ROLES:
            candidate=self.candidate()
            candidate.update(affectedRoles=[role],boxes={role:[0.1,0.1,0.3,0.1]})
            answer['findings'].append(candidate)
        with self.assertRaisesRegex(ValueError,'三端'):
            visual.parse(answer,self.handoff())

    def test_up_to_three_short_anchors_must_not_be_reduced_to_one_easy_label(self):
        handoff=self.handoff()
        handoff['anchors']['id:another']=copy.deepcopy(handoff['anchors']['id:label'])
        with self.assertRaisesRegex(ValueError,'数量'):
            visual.parse(self.answer(),handoff)
        self.assertEqual(visual._reply_schema(handoff['anchors'])['properties']['readings']['minItems'],2)

    def test_nonempty_readings_require_that_roles_actual_visible_anchor(self):
        for invalid in ('absent','hidden','unknown','offscreen'):
            handoff=self.handoff();node=handoff['anchors']['id:label']['phone']
            if invalid=='absent':del handoff['anchors']['id:label']['phone']
            elif invalid=='hidden':node['effective_visible']=False
            elif invalid=='unknown':node['effective_visible']=None
            else:node['model_rect']['x']=1.2
            with self.subTest(invalid=invalid),self.assertRaisesRegex(ValueError,'可见'):
                visual.parse(self.answer(),handoff)
        # A missing-content candidate may still cite null at an absent role.
        handoff=self.handoff();del handoff['anchors']['id:label']['phone']
        answer=self.answer(phone=None);candidate=self.candidate();candidate['kind']='missing-content'
        answer['findings']=[candidate]
        self.assertEqual(visual.parse(answer,handoff)['status'],'needs_review')

    def test_unaffected_roles_must_supply_a_consistent_complete_reading_reference(self):
        for tablet,pc in [('Budget','Status'),('Budget','Budget')]:
            answer=self.answer(phone='Current',tablet=tablet,**{'2in1':pc})
            answer['findings']=[self.candidate()]
            with self.subTest(tablet=tablet,pc=pc),self.assertRaisesRegex(ValueError,'对照|未解释'):
                visual.parse(answer,self.handoff())
        answer=self.answer(tablet='Current',**{'2in1':'Current'})
        for role,kind in [('phone','text-clipping'),('tablet','unreadable-content'),('2in1','unreadable-content')]:
            candidate=self.candidate()
            candidate.update(kind=kind,affectedRoles=[role],boxes={role:[0.1,0.1,0.3,0.1]})
            answer['findings'].append(candidate)
        with self.assertRaisesRegex(ValueError,'对照'):
            visual.parse(answer,self.handoff())

