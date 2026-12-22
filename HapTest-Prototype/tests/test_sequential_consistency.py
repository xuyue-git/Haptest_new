"""Sequential scheduling checks; no emulator, window, model or network access."""
from contextlib import contextmanager
import copy
import importlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from haprepair.consistency_discovery import compare_checkpoint, navigation_candidates

ROLES = ('phone', 'tablet', '2in1')


def packet(role, page='root', *, missing=False):
    nodes = [dict(key='content', match='id', type='Text', text=page, enabled=True, visible=True)]
    if page == 'root' and not missing:
        nodes.append(dict(key='settings', match='id', type='Button', text='Settings', clickable=True, enabled=True, visible=True))
    return dict(nodes=nodes, foreground_verified=True, evidence=role+'/evidence.json', screenshot=role+'/native.png')


class FakeApp:
    def __init__(self, role, events, *, missing=False):
        self.role, self.events, self.missing = role, events, missing
        self.target = '127.0.0.1:' + str(5555 + 2*ROLES.index(role))

    def command(self, *args):
        return '21' if args[-1] == 'const.ohos.apiversion' else self.role

    def install(self, hap):
        self.events.append(('install', self.role))
        return packet(self.role, missing=self.missing)

    def launch(self, restart=False):
        return packet(self.role, missing=self.missing)

    def tap(self, selector, label):
        self.events.append(('tap', self.role))
        assert label == 'Settings'
        return packet(self.role, 'settings')


class SequentialTests(unittest.TestCase):
    def setUp(self):
        self.driver = importlib.import_module('haprepair.portal_sequential')
        self.events, self.points = [], []
        self.apps = {r:FakeApp(r, self.events) for r in ROLES}
        self.coverage = {'unexplored': []}
        self.active = None

    @contextmanager
    def session(self, role, batch):
        self.assertIsNone(self.active)
        self.active = role
        self.events.append(('start', role))
        try:
            yield dict(target=self.apps[role].target)
        finally:
            self.events.append(('close', role))
            self.active = None

    def collect(self, points=None, replay=False, session=None):
        return self.driver.collect(self.apps, Path('same.hap'), points or [dict(id='entry',label='Entry',path=[])],
            session or self.session, lambda point,obs:self.points.append((copy.deepcopy(point),copy.deepcopy(obs))),
            self.coverage, max_points=6, max_depth=2, replay=replay)

    def test_single_role_navigation_uses_only_real_role(self):
        result = navigation_candidates({'phone':packet('phone')}, required_roles={'phone'})
        self.assertEqual(set(result['actions'][0]['by_role']), {'phone'})
        self.assertFalse(navigation_candidates({'phone':packet('phone')})['actions'])

    def test_close_precedes_next_start_and_paths_wait_for_all_roles(self):
        identities = self.collect()
        lifecycle = [row for row in self.events if row[0] in ('start','close')]
        self.assertEqual(lifecycle, [('start',r) if n%2==0 else ('close',r)
            for _ in range(2) for r in ROLES for n in range(2)])
        self.assertEqual(set(identities), set(ROLES))
        self.assertEqual(len(self.points), 2)
        self.assertEqual([p[0]['path'] for p in self.points][0], [])
        self.assertEqual(len([e for e in self.events if e[0]=='tap']),3)
        self.assertTrue(all(set(obs)==set(ROLES) for _,obs in self.points))

    def test_missing_other_device_control_is_not_used_for_navigation(self):
        self.apps['tablet'].missing = True
        self.collect()
        self.assertEqual(len(self.points),1)
        self.assertFalse(any(e[0]=='tap' for e in self.events))
        self.assertTrue(any(c['status']=='failed' for c in compare_checkpoint('Entry',self.points[0][1])))

    def test_replay_runs_complete_plan_per_device_without_mutating_plan(self):
        action=navigation_candidates({r:packet(r) for r in ROLES})['actions'][0]
        plan=[dict(id='entry',label='Entry',path=[]),dict(id='settings',label='Settings',path=[action])]
        before=copy.deepcopy(plan)
        self.collect(plan,replay=True)
        self.assertEqual(plan,before)
        self.assertEqual(len([e for e in self.events if e[0]=='start']),3)
        self.assertEqual(len(self.points),2)

    def test_close_failure_prevents_next_device(self):
        @contextmanager
        def denied(role,batch):
            with self.session(role,batch) as device:
                yield device
            raise RuntimeError('close refused')
        with self.assertRaisesRegex(RuntimeError,'close refused'):
            self.collect(session=denied)
        self.assertEqual([e for e in self.events if e[0]=='start'],[('start','phone')])
        self.assertFalse(self.points)

    def test_replay_changed_navigation_is_rejected_and_session_closes(self):
        action=navigation_candidates({r:packet(r) for r in ROLES})['actions'][0]
        self.apps['tablet'].missing=True
        with self.assertRaisesRegex(RuntimeError,'safe|安全'):
            self.collect([dict(id='settings',label='Settings',path=[action])],replay=True)
        self.assertIsNone(self.active)
        self.assertFalse(any(e==('tap','tablet') or e==('start','2in1') for e in self.events))

    def test_manual_running_guest_is_not_closed_or_reused(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(self.driver.startup,'_inventory',return_value={}), \
                patch.object(self.driver.startup,'plan_startups',return_value={'phone':{'reused':True}}), \
                patch.object(self.driver.startup,'ensure_devices') as launch, \
                patch.object(self.driver,'close_owned') as close:
            with self.assertRaisesRegex(RuntimeError,'已运行|手动'):
                with self.driver.single_device('phone',Path(temp)/'diag'): pass
            launch.assert_not_called();close.assert_not_called()

    def test_changed_process_identity_never_sends_close(self):
        child=Mock(pid=123);child.poll.return_value=None
        with tempfile.TemporaryDirectory() as temp, patch.object(self.driver.startup,'_inventory',return_value={'processes':[],'ports':[]}), \
                patch.object(self.driver.subprocess,'run') as close:
            with self.assertRaisesRegex(RuntimeError,'身份'):
                self.driver.close_owned('phone',child,Path(temp))
            close.assert_not_called()

    def test_already_exited_child_never_closes_reused_pid(self):
        child=Mock(pid=123);child.poll.return_value=0
        with tempfile.TemporaryDirectory() as temp, patch.object(self.driver.startup,'_inventory') as inventory:
            result=self.driver.close_owned('phone',child,Path(temp))
            self.assertTrue(result['closed']);inventory.assert_not_called()

    def test_normal_close_success_refusal_and_port_after_close(self):
        from types import SimpleNamespace
        from haprepair.portal_three_start import EMULATOR,DEPLOYED,PROFILES
        name,port=PROFILES['phone']
        process=dict(ProcessId=123,ExecutablePath=str(EMULATOR),
            CommandLine=f'"{EMULATOR}" -hvd "{name}" -path "{DEPLOYED}"')
        before=dict(processes=[process],ports=[dict(LocalPort=port,OwningProcess=123)])
        for code,remaining,success in ((0,False,True),(1,False,False),(0,True,False)):
            with self.subTest(code=code,remaining=remaining),tempfile.TemporaryDirectory() as temp:
                child=Mock(pid=123);child.poll.return_value=None
                after=dict(processes=[],ports=before['ports'] if remaining else [])
                with patch.object(self.driver.startup,'_inventory',side_effect=[before,after]), \
                        patch.object(self.driver,'_creation_ticks',return_value=123456), \
                        patch.object(self.driver.subprocess,'run',return_value=SimpleNamespace(returncode=code,stdout='',stderr='')) as control:
                    if success:self.assertTrue(self.driver.close_owned('phone',child,Path(temp))['closed'])
                    else:
                        with self.assertRaises(RuntimeError):self.driver.close_owned('phone',child,Path(temp))
                    script=control.call_args.args[0][-1]
                    self.assertIn('CloseMainWindow()',script);self.assertIn('StartTime.ToFileTimeUtc()',script)
                    self.assertNotIn('Stop-Process',script);self.assertNotIn('taskkill',script)
                    self.assertNotIn('-Force',script)

    def test_sequential_worker_never_uses_legacy_tree_kill_supervisor(self):
        from scripts import portal_consistency_job as worker
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'source';source.mkdir()
            hap=root/'app.hap';hap.touch();baseline=root/'baseline.json';baseline.write_text('{}')
            lease=[]
            @contextmanager
            def owned_lease():
                lease.append(True)
                try:yield
                finally:lease.clear()
            def run(*args,**kwargs):
                self.assertEqual(lease,[True]);self.assertEqual(kwargs['execution_mode'],'sequential')
                return {'verdict':'passed'}
            with patch.object(worker,'ROOT',root),patch.object(worker,'device_lease',owned_lease), \
                    patch.object(worker,'verify_build_baseline'),patch.object(worker,'finish_values',return_value={'phase':'awaiting_review'}), \
                    patch.object(worker,'ensure_devices') as all_guests,patch.object(worker,'supervise_native') as legacy, \
                    patch('scripts.consistency_dynamic.run',side_effect=run) as execution:
                self.assertEqual(worker.supervise(source,hap,baseline,root/'out/portal-runs/fixture',execution_mode='sequential'),0)
            all_guests.assert_not_called();legacy.assert_not_called();execution.assert_called_once()
            self.assertEqual(lease,[])


if __name__ == '__main__':
    unittest.main()
