"""When the device stage retries, when it stops, and what a stopped run repeats. No emulator is started."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import layout_repair_run as run


class DeviceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder, self.boots, self.results, self.ports = Path(temporary.name), [], [], []
        (self.folder/'package-1.json').write_text(json.dumps(dict(application=dict(bundle='b'))), encoding='utf-8')
        self.joplin = joplin = object.__new__(run.Joplin)
        startup = SimpleNamespace(_inventory=lambda: dict(processes=[], ports=self.ports))
        joplin.folder, joplin.hdc = self.folder, 'hdc'
        joplin.devices = SimpleNamespace(shutil=SimpleNamespace(disk_usage=lambda p: SimpleNamespace(free=10**12)), wait_for_memory=lambda minutes: None,
                                         regular=SimpleNamespace(startup=startup), device_lease=nullcontext, boot=self.boot)
        joplin.runner = self.runner
        for item in (patch.object(run.subprocess, 'run', return_value=SimpleNamespace(stdout='')), patch('builtins.print')):
            item.start()
            self.addCleanup(item.stop)

    def boot(self, role, folder, application):
        self.boots.append(folder.name)
        folder.mkdir()
        return nullcontext(), nullcontext(dict(reused=False, target='t'))

    def runner(self, role, package, target, output, record):
        def work():
            result = self.results.pop(0)
            output.mkdir()
            (output/'report.json').write_text(json.dumps(result), encoding='utf-8')
            return result
        return SimpleNamespace(walk=work, run=work)

    def test_tool_failure_is_retried_and_finished_work_is_reused(self):
        self.results = [dict(verdict='error', harness_error='screenshot', checks=[]), dict(verdict='passed', checks=[])]
        self.assertEqual(self.joplin.device(1, 'tasks', '2in1').name, 'native-tasks-1-2in1-2')
        self.assertEqual(self.joplin.device(1, 'tasks', '2in1').name, 'native-tasks-1-2in1-2')
        self.assertEqual(len(self.boots), 2)

    def test_wrong_application_result_is_never_retried(self):
        self.results = [dict(verdict='failed', checks=[])]
        self.joplin.device(1, 'tasks', 'phone')
        self.assertEqual(len(self.boots), 1)

    def test_three_tool_failures_stop(self):
        self.results = [dict(verdict='error', harness_error='screenshot', checks=[])]*5
        with self.assertRaisesRegex(RuntimeError, '连续 3 次没有跑完.*screenshot'):
            self.joplin.device(1, 'walk', 'phone')
        self.assertEqual(len(self.boots), 3)

    def test_other_emulator_stops_before_any_start(self):
        self.ports = [dict(LocalPort=5555, OwningProcess=1)]
        ready = self.joplin.ready
        self.joplin.ready = lambda: ready(pause=lambda seconds: None)
        with self.assertRaisesRegex(RuntimeError, '占用着端口 5555'):
            self.joplin.device(1, 'walk', 'phone')
        self.assertEqual(self.boots, [])
        self.ports, self.results = [], [dict(verdict='captured')]
        self.assertEqual(self.joplin.device(1, 'walk', 'phone').name, 'native-walk-1-phone-1')


class ApprovalTests(unittest.TestCase):
    def test_approval_must_repeat_the_plan(self):
        plan = dict(endpoint='e', model='m', maxOutputTokens=8192, firstBodySHA256='a', maxRequests=3)
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder/'plan.json').write_text(json.dumps(plan), encoding='utf-8')
            for change in (dict(firstBodySHA256='b'), dict(model='x'), dict(endpoint='x'), dict(maxOutputTokens=9000)):
                (folder/'approval.json').write_text(json.dumps(dict(plan, **change)), encoding='utf-8')
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, '批准内容与计划不符'):
                    run.approval_of(folder)
            (folder/'approval.json').write_text(json.dumps(plan), encoding='utf-8')
            self.assertEqual(run.approval_of(folder), plan)


if __name__ == '__main__':
    unittest.main()
