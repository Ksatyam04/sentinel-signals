"""Bind job subprocesses to the lifetime of their supervising worker."""

from contextlib import contextmanager, nullcontext
import os
import subprocess
import sys
from threading import Thread
from uuid import uuid4


if os.name == "nt":
    from ctypes import Structure, WinDLL, WinError, byref, c_size_t, c_uint64, sizeof
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LARGE_INTEGER, LPCWSTR, LPVOID

    class BasicLimits(Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", LARGE_INTEGER), ("PerJobUserTimeLimit", LARGE_INTEGER),
            ("LimitFlags", DWORD), ("MinimumWorkingSetSize", c_size_t),
            ("MaximumWorkingSetSize", c_size_t), ("ActiveProcessLimit", DWORD),
            ("Affinity", c_size_t), ("PriorityClass", DWORD), ("SchedulingClass", DWORD),
        ]

    class ExtendedLimits(Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits), ("IoInfo", c_uint64 * 6),
            ("ProcessMemoryLimit", c_size_t), ("JobMemoryLimit", c_size_t),
            ("PeakProcessMemoryUsed", c_size_t), ("PeakJobMemoryUsed", c_size_t),
        ]

    kernel = WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (LPVOID, LPCWSTR)
    kernel.CreateJobObjectW.restype = HANDLE
    kernel.SetInformationJobObject.argtypes = (HANDLE, DWORD, LPVOID, DWORD)
    kernel.SetInformationJobObject.restype = BOOL
    kernel.OpenJobObjectW.argtypes = (DWORD, BOOL, LPCWSTR)
    kernel.OpenJobObjectW.restype = HANDLE
    kernel.GetCurrentProcess.argtypes = ()
    kernel.GetCurrentProcess.restype = HANDLE
    kernel.AssignProcessToJobObject.argtypes = (HANDLE, HANDLE)
    kernel.AssignProcessToJobObject.restype = BOOL
    kernel.CloseHandle.argtypes = (HANDLE,)
    kernel.CloseHandle.restype = BOOL

    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_OBJECT_ASSIGN_PROCESS = 0x0001
    JOB_NAME = "SENTINEL_WORKER_JOB_OBJECT"

    @contextmanager
    def windows_job():
        name = f"Local\\SentinelWorker-{uuid4()}"
        job = kernel.CreateJobObjectW(None, name)
        if not job:
            raise WinError()
        try:
            limits = ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                                  byref(limits), sizeof(limits)):
                raise WinError()
            yield name
        finally:
            kernel.CloseHandle(job)

    def contain_child():
        name = os.environ.pop(JOB_NAME, None)
        if name is None:
            raise RuntimeError("A Windows job subprocess needs a supervising worker.")
        job = kernel.OpenJobObjectW(JOB_OBJECT_ASSIGN_PROCESS, False, name)
        if not job:
            raise WinError()
        try:
            # The Python virtual-environment launcher can be a separate process.
            # Attach the interpreter that will execute the actual workload.
            if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
                raise WinError()
        finally:
            kernel.CloseHandle(job)


@contextmanager
def start_job(command, *, env=None, **kwargs):
    """Create the lifetime guard before launching the subprocess."""
    child = None
    lifetime = windows_job() if os.name == "nt" else nullcontext()
    try:
        with lifetime as job:
            stdin = subprocess.PIPE
            if job is not None:
                env = {**(os.environ if env is None else env), JOB_NAME: job}
                stdin = subprocess.DEVNULL
            child = subprocess.Popen(command, stdin=stdin, env=env, **kwargs)
            yield child
    finally:
        if child is not None:
            if child.stdin is not None:
                child.stdin.close()
            elif child.poll() is None:
                try:
                    # The virtual-environment launcher waits for its interpreter.
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def watch_worker() -> None:
    if os.name == "nt":
        contain_child()
        return

    descriptor = sys.stdin.fileno()

    def wait_for_worker():
        try:
            os.read(descriptor, 1)
        finally:
            os._exit(1)

    Thread(target=wait_for_worker, name="worker-liveness", daemon=True).start()
