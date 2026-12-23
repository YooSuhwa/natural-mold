"""Start the processes that a test kills from a server that has already loaded the application.

A spawned process loads the whole application first, which takes ten seconds and has nothing to
do with recovery. The server loads it once per pytest process, and every process is a fork of it.
``test_worker_checkpoint_startup.py`` still starts from nothing, as real workers do.

The server keeps the environment of the moment it started: pass a process the address of its
database as an argument. Call ``start`` in a thread, because the first one waits for the server.
"""

from __future__ import annotations

import multiprocessing
import os
from multiprocessing.context import ForkServerContext, ForkServerProcess

import app.main  # noqa: F401 - what the server loads for all of them

_LOADED_IN = os.getpid()


class _AppProcess(ForkServerProcess):
    def run(self) -> None:
        if os.getpid() == _LOADED_IN:
            raise RuntimeError("앱이 미리 불려 있지 않아 이 프로세스가 직접 불러왔습니다.")
        super().run()


class _AppContext(ForkServerContext):
    Process = _AppProcess


APP_PROCESSES = _AppContext()
multiprocessing.set_forkserver_preload([__name__])
