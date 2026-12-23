"""Temporary CI measurement: which calls handed to another thread take long, and where the time goes.

Every call to a database thread or to the default executor has a slot in a shared table while it is
under way. stall_sampler.py, a separate process, reads the table and looks at the kernel's side.
"""

from __future__ import annotations

import asyncio
import faulthandler
import gc
import json
import mmap
import os
import signal
import struct
import sys
import tempfile
import threading
import time
from collections import defaultdict
from pathlib import Path

OUT = Path(os.environ.get("STALL_PROBE_DIR", "/tmp/stall-probe"))
LIMIT = 0.3
SLOT = struct.Struct("dQQQ")
SLOTS = 128
state = {"node": "", "seq": 0, "gc_start": 0.0, "gc_total": 0.0}
sums = defaultdict(lambda: [0, 0.0, 0.0])
free = list(range(SLOTS))
lock = threading.Lock()

if os.environ.get("STALL_PROBE_MEMORY_FILES"):
    make = tempfile.mkdtemp

    def in_memory(suffix=None, prefix=None, dir=None):
        return make(suffix, prefix, "/dev/shm" if prefix == "moldy-unit-" else dir)

    tempfile.mkdtemp = in_memory


def emit(kind, **values):
    with lock:
        log.write(json.dumps({"at": round(time.monotonic(), 2), "kind": kind, **values}) + "\n")
        log.flush()


def add(name, seconds):
    row = sums[name]
    row[0] += 1
    row[1] += seconds
    row[2] = max(row[2], seconds)


def on_gc(phase, info):
    now = time.monotonic()
    if phase == "start":
        state["gc_start"] = now
        return
    seconds = now - state["gc_start"]
    state["gc_total"] += seconds
    add(f"gc{info['generation']}", seconds)
    if seconds > LIMIT:
        emit("gc", s=round(seconds, 2), node=state["node"][-100:])


def handed(kind, call, thread_of):
    async def wrapped(*args, **kwargs):
        function = args[1] if kind == "db" else args[0]
        rest = args[2:] if kind == "db" else args[1:]
        slot = free.pop() if free else None
        state["seq"] += 1
        sequence = state["seq"]
        began = time.monotonic()
        gc_before = state["gc_total"]
        times = [0.0, 0.0]

        def put(tid):
            if slot is not None:
                SLOT.pack_into(table, slot * SLOT.size, began, tid, kind == "db", sequence)

        def run(*x, **y):
            times[0] = time.monotonic()
            put(threading.get_native_id())
            try:
                return function(*x, **y)
            finally:
                times[1] = time.monotonic()

        put(thread_of(args[0]) or 0)
        try:
            return await (
                call(args[0], run, *rest, **kwargs) if kind == "db" else call(run, *rest, **kwargs)
            )
        finally:
            ended = time.monotonic()
            if slot is not None:
                SLOT.pack_into(table, slot * SLOT.size, 0.0, 0, 0, 0)
                free.append(slot)
            add(kind, ended - began)
            if ended - began > LIMIT:
                named = getattr(function, "args", None) or (function,)
                emit(
                    kind,
                    s=round(ended - began, 2),
                    waited_for_thread=round(times[0] - began, 2) if times[0] else None,
                    ran=round(times[1] - times[0], 2) if times[1] else None,
                    waited_for_loop=round(ended - times[1], 2) if times[1] else None,
                    gc=round(state["gc_total"] - gc_before, 2),
                    seq=sequence,
                    error=type(sys.exception()).__name__,
                    function=getattr(named[0], "__name__", str(named[0]))[:40],
                    argument=str(rest[:1])[:80],
                    node=state["node"][-100:],
                )

    return wrapped


class Timed:
    def __init__(self, inner, where):
        self.inner, self.where = inner, where

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def __aenter__(self):
        self.began, self.gc = time.monotonic(), state["gc_total"]
        return await self.inner.__aenter__()

    async def __aexit__(self, *error):
        seconds = time.monotonic() - self.began
        add("inspection", seconds)
        if seconds > LIMIT:
            emit(
                "inspection",
                s=round(seconds, 2),
                gc=round(state["gc_total"] - self.gc, 2),
                where=self.where,
                error=error[0].__name__ if error[0] else None,
                node=state["node"][-100:],
            )
        return await self.inner.__aexit__(*error)


def pytest_configure(config):
    global log, table
    if not hasattr(config, "workerinput"):
        return
    OUT.mkdir(parents=True, exist_ok=True)
    name = f"{config.workerinput['workerid']}-{os.getpid()}"
    log = open(OUT / f"{name}.jsonl", "a")
    with open(OUT / f"{name}.table", "w+b") as raw:
        raw.truncate(SLOTS * SLOT.size)
        table = mmap.mmap(raw.fileno(), SLOTS * SLOT.size)
    faulthandler.register(signal.SIGUSR1, file=open(OUT / f"{name}.stacks", "a"), all_threads=True)
    gc.callbacks.append(on_gc)
    real = asyncio.timeout

    def timeout(delay):
        frame = sys._getframe(1)
        path = frame.f_code.co_filename
        if delay and "/app/conversation_gate/" in path:
            return Timed(real(delay), f"{path.rsplit('/', 1)[-1]}:{frame.f_lineno}")
        return real(delay)

    asyncio.timeout = timeout
    asyncio.to_thread = handed("thread", asyncio.to_thread, lambda _: 0)
    import aiosqlite.core as core

    core.Connection._execute = handed("db", core.Connection._execute, lambda c: c._thread.native_id)
    state["on"] = True


def pytest_runtest_logstart(nodeid):
    state["node"] = nodeid


def pytest_sessionfinish():
    if state.get("on"):
        status = {}
        if sys.platform == "linux":
            status = dict(
                l.split(":\t", 1) for l in Path("/proc/self/status").read_text().splitlines()
            )
        emit(
            "end",
            rss=status.get("VmHWM", "").strip(),
            threads=threading.active_count(),
            sums={k: [v[0], round(v[1], 2), round(v[2], 2)] for k, v in sorted(sums.items())},
        )
