"""docker-compose.yml hands Bazarr's address and key to both containers that read them: the
web container, so Settings can show .env's as the ones in use, and reefarr-episodemgr, which
calls Bazarr. Read as text, because the yaml module is stubbed in this suite."""

import re
from pathlib import Path

COMPOSE = Path(__file__).resolve().parent.parent / "docker-compose.yml"


def _service(name: str) -> str:
    text = COMPOSE.read_text(encoding="utf-8").replace("\r\n", "\n")
    block = text.split(f"\n  {name}:\n", 1)[1]
    return re.split(r"\n  [a-z][\w-]*:\n|\nnetworks:", block, maxsplit=1)[0]


def test_both_containers_that_read_bazarrs_values_are_given_them():
    for name in ("reefarr-web", "reefarr-episodemgr"):
        block = _service(name)
        for var in ("BAZARR_URL", "BAZARR_API_KEY"):
            assert re.search(rf"^      - {var}=\$\{{{var}:-\}}$", block, re.M), f"{name} lacks {var}"
