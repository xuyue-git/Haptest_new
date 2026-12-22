import json
from pathlib import Path
import unittest
from threading import Event, Thread as RealThread
from unittest.mock import patch
from tests import test_portal_local_flow as local_tests
from haprepair.portal_jobs import PortalError


class PortalVisualFlow(unittest.TestCase):
    setUp = local_tests.LocalFlow.setUp

    def vision(self):
        value=self.local.public(); value['visionEnabled']=True
        return patch.object(self.local,'public',return_value=value)

    def test_requested_visual_review_blocks_other_work_and_settings(self):
        original=self.run.copy()
        with self.vision(), patch('haprepair.visual_consistency.prepare',return_value={'checkpoint_id':'entry'}):
            self.jobs.request_visual(self.run['id'],self.run['reportSha256'],'entry')
        self.assertEqual(self.run['phase'],original['phase'])
        self.assertEqual(self.jobs.active()['id'],self.run['id'])
        with self.assertRaises(PortalError): self.jobs.configure_local_model({'model':'changed'})
        with self.assertRaises(PortalError): self.jobs.approve(self.run['id'],self.run['reportSha256'])
        self.assertIsNone(self.run['approval'])

    def test_wrong_hash_or_nonvision_never_queues_request(self):
        for digest in ('stale',self.run['reportSha256']):
            with self.assertRaises(PortalError): self.jobs.request_visual(self.run['id'],digest,'entry')
        self.thread.assert_not_called()

    def test_worker_error_releases_visual_busy_without_altering_semantic_result(self):
        with self.vision(), patch('haprepair.visual_consistency.prepare',return_value={'checkpoint_id':'entry'}):
            self.jobs.request_visual(self.run['id'],self.run['reportSha256'],'entry')
        call=self.thread.call_args.kwargs
        with patch('haprepair.visual_consistency.invoke',side_effect=ValueError('fixture failure')):
            call['target'](*call['args'])
        self.assertIsNone(self.jobs.active())
        self.assertEqual(self.run['phase'],'awaiting_review')
        self.assertEqual(self.run['visualReviews'][-1]['phase'],'error')
        self.assertFalse(self.run['isActive'])

    def test_restart_marks_unfinished_review_interrupted_without_request(self):
        with self.vision(),patch('haprepair.visual_consistency.prepare',return_value={'checkpoint_id':'entry'}):
            self.jobs.request_visual(self.run['id'],self.run['reportSha256'],'entry')
        from haprepair.portal_jobs import PortalJobs
        restored=PortalJobs(self.jobs.state_dir,model=self.cloud,local_model=self.local)
        self.assertEqual(restored.run(self.run['id'])['visualReviews'][-1]['phase'],'interrupted')
        self.assertIsNone(restored.active())

    def test_connection_check_reserves_activity_before_other_requests_and_releases(self):
        for method, client in ((self.jobs.check_local_model,self.local),(self.jobs.check_model,self.cloud)):
            with self.subTest(method=method.__name__):
                entered, release = Event(), Event()
                outcomes=[]
                def check():
                    entered.set()
                    if not release.wait(5): raise RuntimeError('fixture wait timed out')
                    return {'ok':True}
                def invoke():
                    try: outcomes.append(method())
                    except Exception as error: outcomes.append(error)
                with patch.object(client,'check',side_effect=check,create=True):
                    worker=RealThread(target=invoke,daemon=True); worker.start()
                    try:
                        self.assertTrue(entered.wait(3))
                        self.assertIsNotNone(self.jobs.active())
                        for action in (self.jobs.check_model,self.jobs.check_local_model,
                                       lambda:self.jobs.configure_model({'model':'changed'}),
                                       lambda:self.jobs.configure_local_model({'model':'changed'}),
                                       lambda:self.jobs.start(self.project['id'],test_mode='three-device-consistency'),
                                       lambda:self.jobs.request_visual(self.run['id'],self.run['reportSha256'],'entry')):
                            with self.assertRaises(PortalError) as caught: action()
                            self.assertEqual(caught.exception.status,409)
                    finally:
                        release.set(); worker.join(5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(outcomes,[{'ok':True}])
                self.assertIsNone(self.jobs.active())

    def test_connection_check_failure_also_releases_activity(self):
        from haprepair.portal_model import ModelAPIError
        for method,client,error in ((self.jobs.check_local_model,self.local,ValueError('fixture')),
                                    (self.jobs.check_model,self.cloud,ModelAPIError('fixture'))):
            with patch.object(client,'check',side_effect=error,create=True):
                with self.assertRaises(PortalError) as caught: method()
            self.assertEqual(caught.exception.status,502)
            self.assertIsNone(self.jobs.active())

    def test_visual_approval_uses_explicit_candidate_selection_even_when_semantics_pass(self):
        from haprepair.portal_jobs import sha
        report = json.loads(self.report.read_text(encoding='utf-8'))
        report['verdict'] = 'passed'
        self.report.write_text(json.dumps(report), encoding='utf-8')
        self.run['reportSha256'] = sha(self.report)
        review_id = 'v' + 'a'*16
        self.run['visualReviews'] = [dict(id=review_id, phase='completed')]
        selected = {'candidate_ids': ['actual-candidate'], 'checkpoint_id': 'entry'}
        original = self.repair.prepare.side_effect
        def prepare(baseline, folder, candidate, **kwargs):
            self.assertEqual(kwargs.pop('visual_selection'), selected)
            return original(baseline, folder, candidate, **kwargs)
        self.repair.prepare.side_effect = prepare
        with patch('haprepair.visual_consistency.select_candidates', return_value=selected) as select, \
                patch('haprepair.visual_consistency.validate_selection'):
            self.jobs.approve(self.run['id'], self.run['reportSha256'],
                              visual={'reviewId': review_id, 'candidateIds': ['actual-candidate']})
        self.assertEqual(select.call_count, 1)
        self.assertEqual(self.run['approval']['visualSelection'], selected)
        self.assertEqual(json.loads(self.report.read_text(encoding='utf-8'))['verdict'], 'passed')

    def test_unknown_visual_review_does_not_prepare_or_request_repair(self):
        with self.assertRaises(PortalError):
            self.jobs.approve(self.run['id'], self.run['reportSha256'],
                              visual={'reviewId': '../other', 'candidateIds': ['x']})
        self.repair.prepare.assert_not_called()
        self.thread.assert_not_called()


if __name__=='__main__': unittest.main()
