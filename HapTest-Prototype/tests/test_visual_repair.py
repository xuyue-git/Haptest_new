"""Visual repairs require bound human selection and a separate replay review."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from haprepair import consistency_repair as repair, visual_consistency as visual
from haprepair.portal_local_model import PortalLocalModel
from haprepair.consistency_discovery import compare_checkpoint
from tests import test_consistency_local_repair as fixtures
from tests.test_portal_consistency import replace_fixture_text
from tests.test_visual_consistency import fixture_answer


class VisualRepairTests(unittest.TestCase):
    setUp = fixtures.FullRepairTests.setUp
    fixture = fixtures.FullRepairTests.fixture
    make_failure = fixtures.FullRepairTests.make_failure

    def baseline(self):
        path = self.make_failure()
        report = repair.read(path)
        point = report['checkpoints'][0]
        replace_fixture_text(report,path.parent,'tablet',next(n['text'] for n in point['observations']['phone']['nodes'] if n.get('key')=='content-0'))
        point['checks'] = compare_checkpoint(point['label'], point['observations'])
        report.update(checks=point['checks'], verdict='passed')
        path.write_text(json.dumps(report), encoding='utf-8')
        return path

    def review(self, path, directory, *, findings=True):
        model = PortalLocalModel()
        model.configure({'model': 'fixture', 'visionEnabled': True})
        handoff = visual.prepare(path, 'entry')
        candidate = dict(kind='text-clipping', anchor=next(iter(handoff['anchors'])),
                         affectedRoles=['phone'], description='human must check raw screenshot',
                         boxes={'phone': [0.1, 0.02, 0.2, 0.04]})
        raw = {'done': True, 'message': {'content': json.dumps(fixture_answer(handoff,findings=[candidate] if findings else []))}}
        with patch.object(model, '_request', return_value=raw):
            return visual.invoke(model, handoff, directory)

    def test_passed_semantic_report_needs_nonempty_bound_visual_selection(self):
        path = self.baseline()
        folder = self.root / 'review'
        result = self.review(path, folder)
        ids = [result['findings'][0]['id']]
        for invalid in ([], ['invented'], ids + ids):
            with self.assertRaises(ValueError): visual.select_candidates(path, folder, invalid)
        selected = visual.select_candidates(path, folder, ids)
        output = self.root / 'repair'
        repair.prepare(path, output, self.root / 'candidate', visual_selection=selected)
        handoff = repair.read(output / 'model-handoff.json')
        self.assertEqual(handoff['visual_selection'], selected)
        self.assertEqual(repair.read(path)['verdict'], 'passed')
        self.assertIn('human_confirmed_visual', handoff['messages'][-1]['content'])
        (folder / 'response.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError): repair._guards(output)

    def test_empty_visual_review_cannot_create_repair(self):
        path = self.baseline()
        folder = self.root / 'review'
        self.review(path, folder, findings=False)
        with self.assertRaises(ValueError): visual.select_candidates(path, folder, ['invented'])

    def test_visual_acceptance_requires_new_review_and_explicit_human_confirmation(self):
        path = self.baseline()
        folder = self.root / 'review'
        result = self.review(path, folder)
        selected = visual.select_candidates(path, folder, [result['findings'][0]['id']])
        output = self.root / 'repair'
        repair.prepare(path, output, self.root / 'candidate', visual_selection=selected)
        # Acceptance must not treat a semantic pass or an empty model answer as visual proof.
        self.assertFalse(repair.visual_acceptance(output, path)['visual_human_review'])
        empty = self.root / 'new-review'
        self.review(path, empty, findings=False)
        with self.assertRaises(ValueError): repair.confirm_visual(output, path, empty)

        import shutil
        response = self.root/'response.json'
        response.write_text(json.dumps(dict(rationale='fixture only', edits=[dict(
            path='feature/src/main/ets/pages/Main.ets', old='original', new='fixed')])), encoding='utf-8')
        repair.apply(output, response)
        candidate = self.root/'candidate'
        built = dict(source=str(candidate), source_hashes=repair.hashes(candidate),
                     hap=str(self.hap), hap_sha256=repair.sha(self.hap))
        (output/'build.json').write_text(json.dumps(built), encoding='utf-8')
        replay_dir = self.root/'replay/consistency'
        shutil.copytree(path.parent, replay_dir)
        report = repair.read(path)
        report.update(**built, plan_mode='replay')
        plan = repair.read(output/'plan.json')
        report['replay_origin'] = {key:plan[key] for key in ('source_hashes','hap_sha256')}
        (replay_dir.parent/'consistency-build.json').write_text(json.dumps(built), encoding='utf-8')
        replay = replay_dir/'report.json'
        replay.write_text(json.dumps(report), encoding='utf-8')
        pending = repair.accept(output, replay)
        self.assertFalse(pending['accepted'])
        self.assertTrue(all(value for key,value in pending['guards'].items() if key != 'visual_human_review'))
        new_review = self.root/'replay-review'
        self.review(replay, new_review, findings=False)
        self.assertFalse(repair.accept(output, replay)['accepted'])
        self.assertTrue(repair.confirm_visual(output, replay, new_review)['accepted'])
        self.assertTrue(repair.accept(output, replay)['accepted'])
        (new_review/'response.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError): repair.accept(output, replay)
