"""A request carrying a secret goes to the address it was given and nowhere else.

requests takes a session's own headers along to wherever a redirect points, and turns a redirected
POST into a GET: a wrong sonarr.url handed the API key to another host, and a command came back 200
with nothing run. Asked of the real requests, in a process of its own, because the suite's is a stub.
"""

from __future__ import annotations

import http.server
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from reefarr import manage, web

ASK = """
import json, sys
import requests
from reefarr import catalogues
from reefarr.sonarr import Sonarr
base, what = sys.argv[1:]
catalogues.CS_LOGIN, catalogues.CS_API = base + "/v1/login", base
sonarr = Sonarr(base, "s3cret")
ask = {"get": lambda: sonarr.all_series(), "paged": lambda: sonarr.missing(),
       "command": lambda: sonarr.search_episodes([1]), "delete": lambda: sonarr.delete_episode_file(1),
       "login": lambda: catalogues.curiositystream_token({"username": "a", "password": "s3cret"}),
       "catalogue": lambda: catalogues._cs_pages("series", "s3cret", 5)}[what]
try:
    print(json.dumps(["answered", ask()]))
except requests.exceptions.RequestException as exc:
    print(json.dumps(["failed", type(exc).__name__]))
"""


@pytest.fixture(scope="module")
def host():
    asked = []

    class Moved(http.server.BaseHTTPRequestHandler):
        def _any(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            asked.append(self.path.split("?")[0])
            moved = not self.path.startswith("/elsewhere")
            body = b'{"records": [], "message": {"auth_token": "t"}}'
            self.send_response(302 if moved else 200)
            if moved:
                self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST = do_DELETE = _any

        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Moved)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", asked
    server.shutdown()
    server.server_close()


def _ask(host, what):
    base, asked = host
    asked.clear()
    got = subprocess.run([sys.executable, "-c", ASK, base, what], capture_output=True, text=True,
                         timeout=60, cwd=Path(__file__).resolve().parents[1])
    if "No module named" in got.stderr:
        pytest.skip("the real requests isn't installed")
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout), list(asked)


@pytest.mark.parametrize("what", ["get", "paged", "command", "delete"])
def test_sonarrs_key_goes_nowhere_else_and_the_call_fails(host, what):
    said, asked = _ask(host, what)
    assert said == ["failed", "TooManyRedirects"]
    assert len(asked) == 1 and "/elsewhere" not in asked


class _Moved(Exception):
    """What requests raises for one: it has the answer on it."""

    class response:
        status_code = 302


def test_the_operator_is_sent_to_the_address_and_not_to_the_key():
    for said in (manage._sonarr_failed(_Moved()), " ".join(map(str, web._sonarr_failed(_Moved())))):
        assert "Sonarr answered HTTP 302" in said and "sonarr.url" in said
        assert "SONARR_API_KEY" not in said


@pytest.mark.parametrize("what", ["login", "catalogue"])
def test_nor_does_curiositystreams_login_or_token(host, what):
    got, asked = _ask(host, what)
    if what == "catalogue":
        assert got == ["answered", [[], False]], "a redirect is no page, whatever its body says"
    assert len(asked) == 1 and "/elsewhere" not in asked
