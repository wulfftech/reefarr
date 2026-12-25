"""Docker's health checks for the web UI and the fallback (docker-compose.yml's healthcheck:).

Each says whether its container is doing its job, from outside the process doing it: exit 0
for yes and 1 for no, with one line saying which, which `docker inspect` keeps.

    python -m reefarr.health web 8600
    python -m reefarr.health fallback
    python -m reefarr.health split
    python -m reefarr.health verify
    python -m reefarr.health episodemgr

The web UI is healthy when it answers /healthz, a page that reads neither config.yml nor
Sonarr: a broken config or Sonarr down is something every page says on screen, not a
container that has stopped answering. The fallback is healthy when its file has been written
within fallback.QUIET, the rule its own page uses to say it isn't answering: it writes once a
minute while it waits and after every search while it runs.

Not the fetch loop. Between cycles it sleeps for up to an hour with nothing written, so there
is no sign of life to check without adding one.

A module of its own, so the check imports what it needs and not the whole program (yt-dlp
among it): Docker runs one every minute.
"""

from __future__ import annotations

import datetime as dt
import os
import sys
import urllib.request
from pathlib import Path

# where the fallback's file is when config.yml can't be read to say: the default every
# install has. A config.yml that won't load is the loop's and the pages' to say, and the
# fallback carries on with the last one it loaded, writing where that said
_FALLBACK_FILE = Path("/config/.fallback.json")
_SPLIT_FILE = Path("/config/.split.json")
_VERIFY_FILE = Path("/config/.verify.json")


def web(port: int) -> tuple[bool, str]:
    """Whether the web UI on `port` answers /healthz as itself. What went wrong is said by
    its type: the address is this container's own, and nothing else is worth repeating."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as answer:
            body = answer.read(16)
            status = answer.status
    except Exception as exc:  # noqa: BLE001 - any failure to answer is the answer
        return False, f"the web UI didn't answer ({type(exc).__name__})"
    if status == 200 and body == b"ok":
        return True, "the web UI answered"
    return False, "the web UI answered, but not as itself"


def fallback(config_path: str | Path | None = None,
             now: dt.datetime | None = None) -> tuple[bool, str]:
    """Whether the fallback has written its file within fallback.QUIET. config.yml is where
    TVG_CONFIG says, as for every other command (the image sets it)."""
    from . import fallback as fallback_module
    from .config import Config

    config_path = config_path or os.environ.get("TVG_CONFIG", "/config/config.yml")
    try:
        path = Config.load(config_path).fallback_file
    except (Exception, SystemExit):  # noqa: BLE001 - SystemExit is how Config.load refuses
        path = _FALLBACK_FILE
    state = fallback_module.read(path)
    now = now or dt.datetime.now(dt.timezone.utc)
    if fallback_module.quiet(state, now):
        if state.get("updated") is None:
            return False, "the fallback hasn't written its file"
        return False, f"the fallback hasn't written its file for over {_minutes(fallback_module.QUIET)}"
    return True, "the fallback is writing its file"


def split(config_path: str | Path | None = None,
          now: dt.datetime | None = None) -> tuple[bool, str]:
    """Whether the splitter has written .split.json within its QUIET, the rule its page uses to
    say it isn't answering. It writes once a minute while off or idle, and at least once a
    turn while it measures or cuts."""
    from .config import Config
    from .split import daemon, state

    config_path = config_path or os.environ.get("TVG_CONFIG", "/config/config.yml")
    try:
        path = Config.load(config_path).split_file
    except (Exception, SystemExit):  # noqa: BLE001 - SystemExit is how Config.load refuses
        path = _SPLIT_FILE
    data = state.read(path)
    now = now or dt.datetime.now(dt.timezone.utc)
    if daemon.quiet(data, now):
        if data.get("updated") is None:
            return False, "the splitter hasn't written its file"
        return False, f"the splitter hasn't written its file for over {_minutes(daemon.QUIET)}"
    return True, "the splitter is writing its file"


def verify(config_path: str | Path | None = None,
           now: dt.datetime | None = None) -> tuple[bool, str]:
    """Whether episode verification has written .verify.json within its QUIET, the rule its page
    uses to say it isn't answering. It writes once a minute while off or idle, and at least once
    a turn while it checks."""
    from .config import Config
    from .verify import daemon, state

    config_path = config_path or os.environ.get("TVG_CONFIG", "/config/config.yml")
    try:
        path = Config.load(config_path).verify_file
    except (Exception, SystemExit):  # noqa: BLE001 - SystemExit is how Config.load refuses
        path = _VERIFY_FILE
    data = state.read(path)
    now = now or dt.datetime.now(dt.timezone.utc)
    if daemon.quiet(data, now):
        if data.get("updated") is None:
            return False, "verification hasn't written its file"
        return False, f"verification hasn't written its file for over {_minutes(daemon.QUIET)}"
    return True, "verification is writing its file"


def episodemgr(config_path: str | Path | None = None,
               now: dt.datetime | None = None) -> tuple[bool, str]:
    """Whether the reefarr-episodemgr container is healthy: both its daemons are writing their
    files, each within its own QUIET. Either one stale is unhealthy, and says which."""
    for check in (split, verify):
        healthy, said = check(config_path, now)
        if not healthy:
            return False, said
    return True, "the splitter and verification are writing their files"


def _minutes(span: dt.timedelta) -> str:
    return f"{int(span.total_seconds() // 60)} minutes"


def main(argv: list[str]) -> int:
    if argv[:1] == ["web"] and len(argv) == 2 and argv[1].isdigit():
        healthy, said = web(int(argv[1]))
    elif argv == ["fallback"]:
        healthy, said = fallback()
    elif argv == ["split"]:
        healthy, said = split()
    elif argv == ["verify"]:
        healthy, said = verify()
    elif argv == ["episodemgr"]:
        healthy, said = episodemgr()
    else:
        print("usage: python -m reefarr.health web PORT | fallback | split | verify | episodemgr")
        return 2
    print(said)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
