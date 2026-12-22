"""Windows 11 may ignore timeBeginPeriod for a process whose window is fully covered or minimised (Microsoft, timeBeginPeriod remarks).
The emulator then delivers its virtual timer too slowly and the guest kernel stops with "IO-APIC + timer doesn't work".
This asks Windows to honour the timer request of the emulator process started here. Only that process; nothing system-wide, gone when it exits."""
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess

PROCESS_POWER_THROTTLING = 4
IGNORE_TIMER_RESOLUTION = 0x4


class State(ctypes.Structure):
    _fields_ = [('Version', wintypes.ULONG), ('ControlMask', wintypes.ULONG), ('StateMask', wintypes.ULONG)]


def honour_timer(handle):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    call = kernel.SetProcessInformation
    call.argtypes, call.restype = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL
    state = State(1, IGNORE_TIMER_RESOLUTION, 0)
    if not call(int(handle), PROCESS_POWER_THROTTLING, ctypes.byref(state), ctypes.sizeof(state)):
        raise ctypes.WinError(ctypes.get_last_error())


def install(emulator):
    original = subprocess.Popen

    class Popen(original):
        def __init__(self, args, *rest, **options):
            super().__init__(args, *rest, **options)
            if isinstance(args, (list, tuple)) and Path(str(args[0])) == Path(emulator):
                honour_timer(self._handle)
                print('已为模拟器进程', self.pid, '开启始终遵守计时请求', flush=True)
    subprocess.Popen = Popen
