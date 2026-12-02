"""Cumulative CPU seconds for a server or a postmaster and its direct workers."""

from __future__ import annotations

import ctypes
import errno
import os
import sys
from functools import cache
from pathlib import Path


class _DarwinUsage(ctypes.Structure):
    # sys/resource.h: rusage_info_v1. User/system values are Mach absolute ticks.
    _fields_ = [
        ("uuid", ctypes.c_uint8 * 16),
        ("user", ctypes.c_uint64),
        ("system", ctypes.c_uint64),
        ("through_exit_time", ctypes.c_uint64 * 8),
        ("child_user", ctypes.c_uint64),
        ("child_system", ctypes.c_uint64),
        ("through_child_elapsed", ctypes.c_uint64 * 4),
    ]


@cache
def _darwin() -> tuple[ctypes.CDLL, float]:
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    lib.proc_pid_rusage.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
    lib.proc_listchildpids.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_int)
    clock = (ctypes.c_uint32 * 2)()
    system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    if system.mach_timebase_info(clock) or not clock[1]:
        raise RuntimeError("Cannot read the Mach CPU clock conversion")
    return lib, clock[0] / clock[1] / 1_000_000_000


def _usage(pid: int) -> tuple[int, int]:
    if sys.platform == "darwin":
        lib, _ = _darwin()
        stat = _DarwinUsage()
        if lib.proc_pid_rusage(pid, 1, ctypes.byref(stat)) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(pid))
        return stat.user + stat.system, stat.child_user + stat.child_system
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    user, system, child_user, child_system = map(int, fields[11:15])
    return user + system, child_user + child_system


def _children(pid: int) -> list[int]:
    if sys.platform == "darwin":
        lib, _ = _darwin()
        capacity = 128
        while True:
            buf = (ctypes.c_int * capacity)()
            count = lib.proc_listchildpids(pid, buf, ctypes.sizeof(buf))
            if count < 0:
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error), str(pid))
            if count < capacity:
                return list(buf[:count])
            capacity *= 2
    return [int(p) for p in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]


def process_cpu_seconds(pid: int, *, children: bool = False) -> float:
    """Include live direct workers and CPU retained by their parent after waitpid."""
    if pid <= 0 or sys.platform not in {"darwin", "linux"}:
        raise ValueError("Expected a positive server PID on Darwin or Linux")
    unit = _darwin()[1] if sys.platform == "darwin" else 1 / os.sysconf("SC_CLK_TCK")
    own, reaped = _usage(pid)
    if not children:
        return own * unit

    # Retry across a reap so a backend that exited during this sample contributes once.
    for _ in range(8):
        live = 0
        for child in _children(pid):
            try:
                live += sum(_usage(child))
            except OSError as exc:
                if exc.errno not in (errno.ESRCH, errno.ENOENT):
                    raise
        own, current_reaped = _usage(pid)
        if current_reaped == reaped:
            return (own + reaped + live) * unit
        reaped = current_reaped
    raise RuntimeError(f"Continuously changing worker CPU while sampling PID {pid}")
