"""The reefarr-episodemgr container: the splitter and episode verification, side by side.

Both work on library files that the container sees read-only, and every change either makes to
the library is Sonarr's own import. They share one container so the box runs four containers
and not five, and so one CPU cap (cpus: 2 in docker-compose.yml) covers library work as a whole.
They stay apart from the fetch loop's container because that one exits daily on purpose to
refresh yt-dlp, which would cut a split or a check off mid-file.

Each daemon runs in a process of its own, supervised here, and not as two threads. A crash or
a memory blow-up in one then ends one process and not the other's work mid-file, and each
keeps its `forever()` loop exactly as the `split` and `verify` commands run it. The supervisor
holds one rule: when either child exits, for any reason, it stops the other and itself exits
non-zero, so Docker's `restart: unless-stopped` brings both back together. A child that ended
quietly is as wrong as one that crashed, because both loops are meant to run for good.

SIGTERM (what tini passes to PID 1 on `docker stop`) is passed to both children. Neither child
has a handler, as before: a stop mid-file is said as stopped there when it starts again.
"""

from __future__ import annotations

import functools
import logging
import multiprocessing
import signal
import threading
import time
from typing import Callable, Sequence

log = logging.getLogger(__name__)

# how long a stopped child gets to end before it is killed outright
GRACE = 10.0


def build_split(config_path: str):
    """The splitter's daemon, built as the `split` command builds it. tools/preflight.py calls
    this too, so what it proves is what the container starts."""
    from .config import Config
    from .split import daemon, flow

    return daemon.Daemon(config_path, Config.load(config_path), flow=flow.Flow())


def build_verify(config_path: str):
    """Verification's daemon, built as the `verify` command builds it."""
    from .config import Config
    from .verify import daemon

    return daemon.Daemon(config_path, Config.load(config_path))


def _split_child(config_path: str) -> None:
    build_split(config_path).forever()


def _verify_child(config_path: str) -> None:
    build_verify(config_path).forever()


def children(config_path: str) -> list[tuple[str, Callable[[], None]]]:
    """The two daemons as the `split` and `verify` commands build them. Each loads config.yml
    itself, in its own process, so a reload in one never touches the other. partial objects
    pickle, which spawn (Windows, macOS) needs."""
    return [("split", functools.partial(_split_child, config_path)),
            ("verify", functools.partial(_verify_child, config_path))]


def _stop(procs: Sequence[multiprocessing.Process], grace: float) -> None:
    for proc in procs:
        if proc.is_alive():
            proc.terminate()
    deadline = time.monotonic() + grace
    for proc in procs:
        proc.join(max(0.0, deadline - time.monotonic()))
    for proc in procs:
        if proc.is_alive():
            proc.kill()
            proc.join(5)


def supervise(targets: Sequence[tuple[str, Callable[[], None]]], *, grace: float = GRACE,
              poll: float = 0.5, stop: threading.Event | None = None,
              context: str | None = None) -> int:
    """Run each target in a child process until one exits or `stop` is set. Returns 0 when
    stopped by `stop`, 1 when a child ended; either way every child has been stopped."""
    ctx = multiprocessing.get_context(context)
    stop = stop or threading.Event()
    procs = [ctx.Process(target=target, name=name) for name, target in targets]
    for proc in procs:
        proc.start()
    try:
        while not stop.is_set():
            gone = [p for p in procs if p.exitcode is not None]
            if gone:
                log.error("the %s process ended (exit %s); stopping the other so Docker restarts "
                          "both", gone[0].name, gone[0].exitcode)
                return 1
            stop.wait(poll)
        return 0
    finally:
        _stop(procs, grace)


def run(config_path: str) -> int:
    """The container's command. SIGTERM and SIGINT stop both children and end it cleanly."""
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    return supervise(children(config_path), stop=stop)
