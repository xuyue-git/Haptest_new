"""Attribute only newly observed, timestamped IO-APIC panics to a launch."""
from datetime import datetime,timedelta,timezone
import importlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

MARKER="Kernel panic - not syncing: IO-APIC + timer doesn't work!"

def line(when,message=MARKER):
    return when.strftime('%Y-%m-%d %H:%M:%S.%f')+' [    0.010000] '+message+'\n'

class KernelDiagnostics(unittest.TestCase):
    def watcher(self,path,started):
        module=importlib.import_module('haprepair.emulator_diagnostics') if importlib.util.find_spec('haprepair.emulator_diagnostics') else None
        self.assertIsNotNone(module,'Missing bounded startup kernel-panic diagnostic')
        return module.KernelPanicWatch(path,started_at=started)

    def test_unchanged_old_panic_is_not_a_current_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'kernel.log';started=datetime.now().astimezone()-timedelta(seconds=3)
            path.write_text(line(started-timedelta(days=1)),encoding='utf-8')
            self.assertIsNone(self.watcher(path,started).check())

    def test_new_current_panic_is_identified(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'kernel.log';started=datetime.now().astimezone()-timedelta(seconds=3)
            path.write_text(line(started-timedelta(days=1)),encoding='utf-8')
            watch=self.watcher(path,started)
            with path.open('a',encoding='utf-8') as stream:stream.write(line(datetime.now().astimezone()))
            event=watch.check()
            self.assertEqual(event['code'],'io-apic-timer-kernel-panic')
            self.assertEqual(event['logPath'],str(path))
            self.assertIn(MARKER,event['line'])

    def test_created_or_rotated_log_still_requires_current_timestamp(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'kernel.log';started=datetime.now().astimezone()-timedelta(seconds=3)
            watch=self.watcher(path,started)
            path.write_text(line(started-timedelta(days=1)),encoding='utf-8')
            self.assertIsNone(watch.check())
            path.rename(path.with_suffix('.old'))
            path.write_text(line(datetime.now().astimezone()),encoding='utf-8')
            self.assertEqual(watch.check()['code'],'io-apic-timer-kernel-panic')

    def test_appended_old_or_future_panic_cannot_be_attributed(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'kernel.log';started=datetime.now().astimezone()-timedelta(seconds=3)
            watch=self.watcher(path,started)
            path.write_text(line(started-timedelta(days=1))+line(started+timedelta(days=1)),encoding='utf-8')
            self.assertIsNone(watch.check())

    def test_partial_line_and_other_failure_are_not_guessed(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'kernel.log';started=datetime.now().astimezone()-timedelta(seconds=3)
            watch=self.watcher(path,started)
            path.write_text(line(datetime.now().astimezone(),'Kernel panic - not syncing: another failure')+
                line(datetime.now().astimezone()).split('IO-APIC')[0],encoding='utf-8')
            self.assertIsNone(watch.check())
            with path.open('a',encoding='utf-8') as stream:stream.write("IO-APIC + timer doesn't work!")
            self.assertEqual(watch.check()['code'],'io-apic-timer-kernel-panic')

    def test_missing_or_unreadable_logs_leave_existing_readiness_rules_in_force(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'kernel.log';started=datetime.now().astimezone()
            watch=self.watcher(path,started)
            self.assertIsNone(watch.check())
            with patch.object(Path,'open',side_effect=PermissionError('controlled denied')):
                self.assertIsNone(watch.check())

    def test_naive_start_time_is_rejected(self):
        module=importlib.import_module('haprepair.emulator_diagnostics') if importlib.util.find_spec('haprepair.emulator_diagnostics') else None
        self.assertIsNotNone(module,'Missing bounded startup kernel-panic diagnostic')
        with self.assertRaises(ValueError):module.KernelPanicWatch(Path('unused'),started_at=datetime.now())

    def test_utc_attempt_time_and_local_kernel_time_are_compared_as_instants(self):
        module=importlib.import_module('haprepair.emulator_diagnostics') if importlib.util.find_spec('haprepair.emulator_diagnostics') else None
        self.assertIsNotNone(module,'Missing bounded startup kernel-panic diagnostic')
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'kernel.log';local=timezone(timedelta(hours=8))
            watch=module.KernelPanicWatch(path,started_at=datetime.now(timezone.utc)-timedelta(seconds=3),log_timezone=local)
            path.write_text(line(datetime.now(local)),encoding='utf-8')
            self.assertEqual(watch.check()['code'],'io-apic-timer-kernel-panic')

if __name__=='__main__':unittest.main()
