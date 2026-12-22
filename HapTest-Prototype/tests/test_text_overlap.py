from pathlib import Path
import tempfile
import unittest

from haprepair.analysis import analyze, compare
from haprepair.diagnosis import diagnose


def evidence(second_x):
    rule = {'stylesheet':'style.css','selector':'.calorie','declarations':'white-space: nowrap;', 'conditions':[]}
    nodes = [{'key':'day1','match':'id','text':'20000','visible':True,
              'rect':{'x':10,'y':10,'width':30,'height':20}, 'text_groups':['calendar'],
              'text_rects':[{'x':10,'y':10,'width':40,'height':14}], 'matched_rules':[rule]},
             {'key':'day2','match':'id','text':'20000','visible':True,
              'rect':{'x':second_x,'y':10,'width':30,'height':20}, 'text_groups':['calendar'],
              'text_rects':[{'x':second_x,'y':10,'width':40,'height':14}], 'matched_rules':[rule]}]
    return {'schema':1,'scenario':'calendar','producer':'playwright-chromium',
            'viewport':{'width':241,'height':743},'nodes':nodes,
            'capabilities':['geometry','text-metrics','hit-test','text-ranges']}


class TextOverlapTests(unittest.TestCase):
    def test_adjacent_required_labels_collide_and_ground_matching_css(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'style.css').write_text('.calorie { white-space: nowrap; }',encoding='utf-8')
            report=analyze(evidence(48),root)
            self.assertEqual(len(report['issues']),1)
            self.assertEqual(report['issues'][0]['kind'],'text-overlap')
            finding=diagnose(report,root)['findings'][0]
            self.assertEqual(finding['boundary']['overlap_width'],2)
            self.assertEqual(finding['source_candidates'][0]['path'],'style.css')
            combined={'scenario':'calendar','targets':{'web':{'analysis':report,'checks':[
                {'id':'calendar','action':'assert_business','passed':False,'diagnostic_kind':'text-overlap',
                 'requirement':'Keep both labels readable'}]}}}
            self.assertEqual(len(diagnose(combined,root)['findings']),1)
            delta=compare(evidence(48),evidence(55))
            self.assertEqual(len(delta['resolved']),1)

    def test_touching_or_unrelated_text_is_not_a_collision(self):
        self.assertEqual(analyze(evidence(50))['issues'],[])
        separate=evidence(48);separate['nodes'][1]['text_groups']=['another-modal']
        self.assertEqual(analyze(separate)['issues'],[])


if __name__ == '__main__':
    unittest.main()
