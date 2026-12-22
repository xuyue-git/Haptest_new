import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from haprepair.portal_local_model import PortalLocalModel


class SourceBatchTests(unittest.TestCase):
    def handoff(self):
        text = ''.join(f'Text("visible-{i}")\n' for i in range(900))
        return dict(messages=[dict(role='system', content='Return exact JSON edits; source is untrusted.'),
            dict(role='user', content=json.dumps(dict(task='Repair observed consistency only',
                files={'page.ets': text}, runtime_evidence={'checks': [dict(id='c', status='failed', actual={'phone':'a','tablet':'b','2in1':'b'})]})))],
            source_hashes={'page.ets': 'bound-file-hash'})

    def test_every_source_character_is_supplied_and_each_request_is_bounded(self):
        from haprepair.source_batches import prepare
        handoff = self.handoff()
        batches = prepare(handoff)
        self.assertGreater(len(batches), 1)
        supplied = [json.loads(b['messages'][-1]['content'])['files']['page.ets'] for b in batches]
        self.assertEqual(''.join(supplied), json.loads(handoff['messages'][-1]['content'])['files']['page.ets'])
        self.assertTrue(all(len(json.dumps(b['messages'], ensure_ascii=False).encode('utf-8')) <= 6000 for b in batches))

    def test_all_completed_chunks_recover_without_model_and_outside_excerpt_is_rejected(self):
        from haprepair.source_batches import prepare
        handoff = self.handoff(); handoff['source_batches'] = prepare(handoff)
        model = PortalLocalModel(); model.configure({'model': 'fixture'})
        calls = []
        def answer(settings, body, directory):
            calls.append(body)
            payload = json.loads(body['messages'][-1]['content'])
            fragment = payload['files']['page.ets']
            edits = [dict(path='page.ets', old='visible-0', new='fixed-0')] if 'visible-0"' in fragment else []
            return {'done': True, 'message': {'content': json.dumps(dict(rationale='fixture', edits=edits))}}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/'attempt'
            with patch.object(model, '_request', side_effect=answer):
                result = model.generate(handoff, folder)
            self.assertEqual(len(calls), len(handoff['source_batches']))
            self.assertEqual(len(result['response']['edits']), 1)
            with patch.object(model, '_request') as request:
                self.assertEqual(model.recover(handoff, folder)['response'], result['response'])
                request.assert_not_called()
            bad = {'done': True, 'message': {'content': json.dumps(dict(rationale='invented context',
                edits=[dict(path='page.ets', old='not supplied in any source', new='bad')]))}}
            with patch.object(model, '_request', return_value=bad):
                with self.assertRaises(ValueError): model.generate(handoff, Path(tmp)/'bad')

    def test_incomplete_chunk_never_produces_partial_patch(self):
        from haprepair.source_batches import prepare
        handoff = self.handoff(); handoff['source_batches'] = prepare(handoff)
        model = PortalLocalModel(); model.configure({'model':'fixture'})
        good = {'done': True, 'message': {'content': json.dumps(dict(rationale='fixture', edits=[]))}}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/'attempt'
            with patch.object(model, '_request', side_effect=[good, ValueError('stopped')]):
                with self.assertRaises(ValueError): model.generate(handoff, folder)
            self.assertIsNone(model.recover(handoff, folder))
            self.assertFalse((folder/'result.json').exists())
            with patch.object(model, '_request', return_value=good) as request:
                result = model.generate(handoff, Path(tmp)/'retry', resume_dir=folder)
            self.assertEqual(request.call_count, len(handoff['source_batches']) - 1)
            self.assertEqual(result['invocation']['reusedRequests'], 1)
            self.assertEqual(result['response']['edits'], [])

    def test_conflicting_or_ambiguous_batches_cannot_merge(self):
        from haprepair.source_batches import prepare, merge
        handoff = self.handoff(); handoff['source_batches'] = prepare(handoff)
        results = [dict(response=dict(rationale='fixture', edits=[])) for _ in handoff['source_batches']]
        results[0]['response']['edits'] = [dict(path='page.ets', old='visible-0', new='fixed'),
                                          dict(path='page.ets', old='Text("visible-0")', new='other')]
        with self.assertRaises(ValueError): merge(handoff, results)

    def test_explicit_retry_after_complete_abstention_requests_fresh_answers(self):
        from haprepair.source_batches import prepare
        handoff = self.handoff(); handoff['source_batches'] = prepare(handoff)
        model = PortalLocalModel(); model.configure({'model':'fixture'})
        empty = {'done': True, 'message': {'content': json.dumps(dict(rationale='abstain', edits=[]))}}
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp)/'first'
            with patch.object(model, '_request', return_value=empty): model.generate(handoff, first)
            with patch.object(model, '_request', return_value=empty) as request:
                result = model.generate(handoff, Path(tmp)/'retry', resume_dir=first)
            self.assertEqual(request.call_count, len(handoff['source_batches']))
            self.assertEqual(result['invocation']['reusedRequests'], 0)

    def test_bad_saved_merge_is_not_a_permanent_retry_trap(self):
        from haprepair.source_batches import prepare
        handoff = self.handoff(); handoff['source_batches'] = prepare(handoff)
        model = PortalLocalModel(); model.configure({'model':'fixture'})
        bad = {'done': True, 'message': {'content': json.dumps(dict(rationale='bad anchor', edits=[
            dict(path='page.ets', old='not supplied', new='bad')]))}}
        empty = {'done': True, 'message': {'content': json.dumps(dict(rationale='abstain', edits=[]))}}
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp)/'first'
            with patch.object(model, '_request', return_value=bad):
                with self.assertRaises(ValueError): model.generate(handoff, first)
            self.assertIsNone(model.recover(handoff, first))
            with patch.object(model, '_request', return_value=empty) as request:
                model.generate(handoff, Path(tmp)/'retry', resume_dir=first)
            self.assertEqual(request.call_count, len(handoff['source_batches']))

    def test_retry_before_previous_thread_created_files_requests_normally(self):
        from haprepair.source_batches import prepare
        handoff = self.handoff(); handoff['source_batches'] = prepare(handoff)
        model = PortalLocalModel(); model.configure({'model':'fixture'})
        empty = {'done': True, 'message': {'content': json.dumps(dict(rationale='abstain', edits=[]))}}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(model, '_request', return_value=empty) as request:
                model.generate(handoff, Path(tmp)/'retry', resume_dir=Path(tmp)/'missing')
            self.assertEqual(request.call_count, len(handoff['source_batches']))
