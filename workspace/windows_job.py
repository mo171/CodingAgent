"""A group of processes that Windows ends together.

`taskkill /T` first lists the children and then stops them. One that starts in between
goes on: about 4 of 100 did, if a command was stopped soon after its start. Whatever a
process of a job starts belongs to the job from its first moment.
"""

from __future__ import annotations
import ctypes
from ctypes import wintypes

CREATE_SUSPENDED = 0x4
KILL_ON_JOB_CLOSE = 0x2000
EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
ACCOUNTING = 1  # JobObjectBasicAccountingInformation
# PROCESS_TERMINATE, PROCESS_SET_QUOTA and PROCESS_SUSPEND_RESUME
RIGHTS = 0x0001 | 0x0100 | 0x0800


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_ulonglong * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _Accounting(ctypes.Structure):
    _fields_ = [
        ("Times", ctypes.c_longlong * 4),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


def _load():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    ]
    kernel.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p
    ]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    native = ctypes.WinDLL("ntdll")
    native.NtResumeProcess.argtypes = [wintypes.HANDLE]
    return kernel, native


class Job:
    def __init__(self, pid: int):
        """Takes over a process that was created with CREATE_SUSPENDED, and lets it run.
        Raises OSError. The process is still suspended then."""
        self._kernel, native = _load()
        self._handle = self._check(self._kernel.CreateJobObjectW(None, None))
        process = None
        try:
            process = self._check(self._kernel.OpenProcess(RIGHTS, False, pid))
            self._check(self._kernel.AssignProcessToJobObject(self._handle, process))
            if status := native.NtResumeProcess(process):
                raise OSError(f"NtResumeProcess failed: {status:#x}")
        except OSError:
            self.close()
            raise
        finally:
            if process:
                self._kernel.CloseHandle(process)

    @staticmethod
    def _check(result):
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())
        return result

    def end_with_us(self) -> None:
        """Everything ends when this program does, even by a crash."""
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
        size = ctypes.sizeof(limits)
        self._check(
            self._kernel.SetInformationJobObject(
                self._handle, EXTENDED_LIMITS, ctypes.byref(limits), size
            )
        )

    @property
    def is_active(self) -> bool:
        if not self._handle:
            return False
        numbers = _Accounting()
        size = ctypes.sizeof(numbers)
        self._check(
            self._kernel.QueryInformationJobObject(
                self._handle, ACCOUNTING, ctypes.byref(numbers), size, None
            )
        )
        return numbers.ActiveProcesses > 0

    def stop(self) -> None:
        if self._handle:
            self._check(self._kernel.TerminateJobObject(self._handle, 1))

    def close(self) -> None:
        if self._handle:
            self._kernel.CloseHandle(self._handle)
            self._handle = None
