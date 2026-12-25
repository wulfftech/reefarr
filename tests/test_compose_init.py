"""docker-compose.yml runs both services under tini.

The fetch loop kills a download's process group and the web container kills a
look-up's; either leaves orphans that only a real PID 1 reaps, and only a real
PID 1 passes docker stop's SIGTERM on to python. Read as text, because the yaml
module is stubbed in this suite."""
import re
from pathlib import Path

COMPOSE = Path(__file__).resolve().parent.parent / "docker-compose.yml"


def _services():
    text = COMPOSE.read_text(encoding="utf-8").replace("\r\n", "\n")
    loop, rest = text.split("\n  reefarr-web:", 1)
    web = rest.split("\nnetworks:", 1)[0]
    return {"reefarr": loop, "reefarr-web": web}


def _asks_for_init(block):
    # a real key at service level, not a word in a comment
    return re.search(r"^    init: true[ \t]*$", block, re.M) is not None


def test_both_services_run_under_an_init():
    for name, block in _services().items():
        assert _asks_for_init(block), f"{name} has no `init: true`"


def test_an_init_in_a_comment_does_not_count():
    assert not _asks_for_init("    # init: true\n    restart: always\n")
    assert not _asks_for_init("      init: true\n")
