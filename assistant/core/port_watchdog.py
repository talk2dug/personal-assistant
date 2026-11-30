"""Exit the process when its own listening port stops answering, so the service restarts it.

Why: on Windows, Python 3.12's asyncio proactor can lose its accept loop to a dropped connection
(OSError [WinError 64] "The specified network name is no longer available" in "Accept failed on a
socket"). The port closes, but the process lives on -- background jobs keep logging -- so the
service shows Running and its restart-on-exit never fires. That took JarvisWeb off the air from
03:34 to 10:30 on 2026-11-30. deploy/windows_service.py restarts the child on any exit.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
from typing import Callable

logger = logging.getLogger(__name__)


def port_answers(port: int, host: str = "127.0.0.1", timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def watch(port: int, *, grace: float = 90.0, interval: float = 20.0, misses: int = 3,
          probe: Callable[[int], bool] = port_answers,
          on_dead: Callable[[], None] = lambda: os._exit(1),
          sleep: Callable[[float], None] = time.sleep) -> None:
    """Probe `port` every `interval` s after `grace` s; after `misses` failures in a row, call
    `on_dead` (exit). Waits for the port to answer once first, so a slow start isn't a death."""
    sleep(grace)
    seen = False
    failed = 0
    while True:
        if probe(port):
            seen, failed = True, 0
        elif seen:
            failed += 1
            logger.warning("port watchdog: port %d didn't answer (%d/%d)", port, failed, misses)
            if failed >= misses:
                logger.critical("port watchdog: port %d is dead but the process is alive; exiting "
                                "so the service restarts it", port)
                logging.shutdown()
                on_dead()
                return
        sleep(interval)


def start(port: int, **kw) -> threading.Thread:
    thread = threading.Thread(target=watch, args=(port,), kwargs=kw, name="port-watchdog", daemon=True)
    thread.start()
    return thread
