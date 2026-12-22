"""Only the three configured guests may be launched; running guests are reused."""
import importlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class ThreeStartContract(unittest.TestCase):
    def test_explicit_launch_ports_follow_installed_emulator_contract(self):
        helper = self.helper()
        ports = [port for _,port in helper.PROFILES.values()]
        self.assertTrue(all(10000 <= port <= 16555 for port in ports))
        self.assertEqual(len(set(ports)), 3)
        self.assertNotIn(15557, ports)  # The independent legacy phone profile owns this port.

    def test_owned_legacy_listening_guest_can_still_be_reused(self):
        helper = self.helper()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); self.profiles(root, helper)
            name,_ = helper.PROFILES['phone']
            process = dict(ProcessId=10, ExecutablePath=str(helper.EMULATOR),
                           CommandLine=f'"{helper.EMULATOR}" -hvd "{name}" -path "{root}"')
            plan = helper.plan_startups(dict(processes=[process], ports=[dict(LocalPort=5555,OwningProcess=10)]), root)
            self.assertEqual(plan['phone']['target'], '127.0.0.1:5555')
            self.assertTrue(plan['phone']['reused'])
    def helper(self):
        self.assertIsNotNone(importlib.util.find_spec('haprepair.portal_three_start'))
        return importlib.import_module('haprepair.portal_three_start')

    def profiles(self, root, helper):
        for role, (name, port) in helper.PROFILES.items():
            folder = root / name; folder.mkdir()
            (folder / 'config.ini').write_text(
                f'name={name}\ndeviceType={role}\nhmApiVersion=21\nhw.ramSize=4096\nhvd.path={folder}\n', encoding='utf-8')

    def test_running_profiles_are_reused_even_when_not_yet_in_hdc(self):
        helper = self.helper()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.profiles(root, helper)
            processes = [{'ProcessId': i + 10, 'ExecutablePath': str(helper.EMULATOR),
                          'CommandLine': f'"{helper.EMULATOR}" -hvd "{name}" -path "{root}"'}
                         for i, (name, port) in enumerate(helper.PROFILES.values())]
            plan = helper.plan_startups({'processes': processes, 'ports': []}, root)
            self.assertTrue(all(row['reused'] for row in plan.values()))
            self.assertEqual(len({row['pid'] for row in plan.values()}), 3)

    def test_only_missing_roles_are_planned_and_foreign_port_blocks_start(self):
        helper = self.helper()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); self.profiles(root, helper)
            plan = helper.plan_startups({'processes': [], 'ports': []}, root)
            self.assertEqual(set(plan), {'phone', 'tablet', '2in1'})
            self.assertTrue(all(not row['reused'] for row in plan.values()))
            with self.assertRaisesRegex(RuntimeError, '端口'):
                helper.plan_startups({'processes': [], 'ports': [{'LocalPort': helper.PROFILES['tablet'][1], 'OwningProcess': 999}]}, root)

    def test_single_profile_budget_and_role_selection(self):
        helper=self.helper()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);self.profiles(root,helper)
            plan=helper.plan_startups({'processes':[],'ports':[]},root,roles=('tablet',))
            self.assertEqual(set(plan),{'tablet'})
            admission=helper.memory_admission({'freeVirtualMiB':7000,'freePhysicalMiB':3000},plan)
            self.assertEqual(admission['requiredMiB'],6144)
            for roles in ((),('phone','phone'),('watch',)):
                with self.assertRaises(ValueError):helper.plan_startups({},root,roles=roles)

    def test_wrong_profile_and_duplicate_process_are_rejected_before_launch(self):
        helper = self.helper()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); self.profiles(root, helper)
            name, port = helper.PROFILES['phone']
            process = {'ProcessId': 10, 'ExecutablePath': str(helper.EMULATOR),
                       'CommandLine': f'"{helper.EMULATOR}" -hvd "{name}" -path "{root}"'}
            with self.assertRaisesRegex(RuntimeError, '重复'):
                helper.plan_startups({'processes': [process, dict(process, ProcessId=11)], 'ports': []}, root)
            (root / name / 'config.ini').write_text(f'name={name}\ndeviceType=tablet\nhmApiVersion=21\n')
            with self.assertRaisesRegex(RuntimeError, '配置'):
                helper.plan_startups({'processes': [], 'ports': []}, root)

    def test_ready_running_guests_never_spawn_and_cold_boot_waits_for_api(self):
        helper = self.helper()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tool = root / 'tool.exe'; tool.write_bytes(b'fixture')
            plan = {role: {'target': f'127.0.0.1:{port}', 'profile': name, 'pid': port, 'reused': True}
                    for role, (name, port) in helper.PROFILES.items()}
            polls = 0
            def command(argv, output, label):
                nonlocal polls
                if argv[-2:] == ['list', 'targets']:
                    polls += 1
                    value = '\n'.join(row['target'] for row in plan.values())
                else:
                    value = '' if polls == 1 else '21'
                return {'returncode': 0, 'stdout': value}
            with patch.object(helper, 'EMULATOR', tool), patch.object(helper, 'HDC', tool), \
                    patch.object(helper, '_inventory', return_value={}), \
                    patch.object(helper, 'plan_startups', return_value=plan), \
                    patch.object(helper, '_command', side_effect=command), \
                    patch.object(helper, 'discover_devices', return_value={r:dict(row) for r,row in plan.items()}), \
                    patch.object(helper.time, 'sleep'), patch.object(helper.subprocess, 'Popen') as launch:
                result = helper.ensure_devices(root / 'diagnostics')
            launch.assert_not_called()
            self.assertEqual(polls, 2)
            self.assertEqual(set(result), set(plan))


if __name__ == '__main__':
    unittest.main()

class MemoryAdmissionTests(unittest.TestCase):
    def test_low_or_unknown_memory_blocks_before_launch(self):
        from haprepair import portal_three_start as helper
        for inventory in ({}, {'freeVirtualMiB':100,'freePhysicalMiB':50}):
            with tempfile.TemporaryDirectory() as d:
                root=Path(d); tool=root/'tool'; tool.touch()
                plan={'phone':{'reused':False,'ramMiB':4096,'profile':'fixture','port':5555}}
                with patch.object(helper,'EMULATOR',tool), patch.object(helper,'HDC',tool), patch.object(helper,'_inventory',return_value=inventory), patch.object(helper,'plan_startups',return_value=plan), patch.object(helper.subprocess,'Popen') as launch:
                    with self.assertRaisesRegex(RuntimeError,'内存'): helper.ensure_devices(root/'output')
                    launch.assert_not_called()
    def test_admission_enough_and_reused(self):
        from haprepair.portal_three_start import memory_admission
        self.assertEqual(memory_admission({}, {'phone':{'reused':True}})['requiredMiB'],0)
        result=memory_admission({'freeVirtualMiB':10000,'freePhysicalMiB':5000},{'phone':{'reused':False,'ramMiB':4096}})
        self.assertEqual(result['requiredMiB'],6144)
