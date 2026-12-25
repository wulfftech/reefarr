"""Docker's health checks for the web UI and the fallback (reefarr/health.py).

No service had one, so a web process that was up and no longer answering, or a fallback
that had stopped writing its file, showed in docker ps as up. The web UI is healthy while
it answers /healthz, which reads neither config.yml nor Sonarr; the fallback while its file
was written within fallback.QUIET, the rule its page uses. The fetch loop has no check: it
sleeps up to an hour between cycles with nothing written.
"""

from __future__ import annotations

import datetime as dt
import http.server
import json
import socket
import threading
from pathlib import Path

import pytest

from reefarr import fallback, health
from reefarr import web as web_module

from test_fallback_compose import _service
from test_web import web_client  # noqa: F401

NOW = dt.datetime(2026, 10, 21, 12, 0, tzinfo=dt.timezone.utc)


# ── the web UI ──────────────────────────────────────────────────────────────


def test_healthz_answers_without_reading_config_or_sonarr(web_client, monkeypatch):
    client, _, _ = web_client

    def refuse(*a, **k):
        raise AssertionError("/healthz read config.yml")

    monkeypatch.setattr(web_module.Config, "load", refuse)
    monkeypatch.setattr(web_module, "Sonarr", refuse)

    answer = client.get("/healthz")

    assert answer.status_code == 200
    assert answer.get_data() == b"ok"
    assert answer.headers["Cache-Control"] == "no-store"


@pytest.fixture
def serving():
    """serving(status, body): a server on a free port of this machine, answering /healthz
    with that status and body. Its port is returned; it is shut down after the test."""
    servers = []

    def serve(status: int, body: bytes) -> int:
        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - the stdlib's name
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Answer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_address[1]

    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


def test_a_web_ui_that_answers_as_itself_is_healthy(serving):
    assert health.web(serving(200, b"ok")) == (True, "the web UI answered")


def test_a_web_ui_that_answers_as_something_else_isnt(serving):
    assert health.web(serving(200, b"<html>")) == (False, "the web UI answered, but not as itself")


def test_a_web_ui_answering_an_error_isnt(serving):
    healthy, said = health.web(serving(500, b"ok"))

    assert healthy is False
    assert said == "the web UI didn't answer (HTTPError)"


def test_a_web_ui_nobody_is_listening_for_isnt():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    healthy, said = health.web(port)

    assert healthy is False
    assert said.startswith("the web UI didn't answer (")
    assert "127.0.0.1" not in said


# ── the fallback ────────────────────────────────────────────────────────────


def _config(tmp_path, monkeypatch, fallback_file: Path) -> Path:
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load",
                        lambda *a, **k: {"sonarr": {}, "fallback_file": str(fallback_file)})
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return path


def _written(path: Path, ago: dt.timedelta | None) -> None:
    doc = {"state": "idle"}
    if ago is not None:
        doc["updated"] = (NOW - ago).isoformat(timespec="seconds")
    path.write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.parametrize("ago", [dt.timedelta(seconds=30), dt.timedelta(minutes=14)])
def test_a_fallback_writing_its_file_is_healthy(tmp_path, monkeypatch, ago):
    state = tmp_path / "fb.json"
    _written(state, ago)

    assert health.fallback(_config(tmp_path, monkeypatch, state), now=NOW) == \
        (True, "the fallback is writing its file")


def test_a_fallback_quiet_past_the_rule_its_page_uses_isnt(tmp_path, monkeypatch):
    state = tmp_path / "fb.json"
    _written(state, fallback.QUIET + dt.timedelta(seconds=1))

    assert health.fallback(_config(tmp_path, monkeypatch, state), now=NOW) == \
        (False, "the fallback hasn't written its file for over 15 minutes")


def test_a_fallback_that_never_wrote_isnt(tmp_path, monkeypatch):
    assert health.fallback(_config(tmp_path, monkeypatch, tmp_path / "none.json"), now=NOW) == \
        (False, "the fallback hasn't written its file")


def test_a_config_that_wont_load_is_the_default_file(tmp_path, monkeypatch):
    """A config.yml the fallback can't load is the loop's and the pages' to say, and the
    fallback carries on with the last one it loaded, at the default path everywhere."""
    state = tmp_path / "default.json"
    _written(state, dt.timedelta(minutes=1))
    monkeypatch.setattr(health, "_FALLBACK_FILE", state)

    assert health.fallback(tmp_path / "not-there.yml", now=NOW)[0] is True


def test_the_config_comes_from_tvg_config(tmp_path, monkeypatch):
    state = tmp_path / "fb.json"
    _written(state, dt.timedelta(minutes=1))
    path = _config(tmp_path, monkeypatch, state)
    monkeypatch.setenv("TVG_CONFIG", str(path))
    monkeypatch.setattr(health, "_FALLBACK_FILE", tmp_path / "not-this-one.json")

    assert health.fallback(now=NOW)[0] is True


def test_the_page_and_the_check_use_one_rule():
    """The Quality fallback page's "not answering" and an unhealthy container are the same
    fifteen minutes."""
    assert fallback.QUIET == dt.timedelta(minutes=15)
    assert fallback.quiet({"updated": (NOW - fallback.QUIET).isoformat()}, NOW) is False
    assert fallback.quiet({"updated": (NOW - fallback.QUIET - dt.timedelta(seconds=1)).isoformat()},
                          NOW) is True
    assert fallback.quiet({"updated": None}, NOW) is True


# ── the command, and compose ────────────────────────────────────────────────


@pytest.mark.parametrize("argv", [[], ["web"], ["web", "x"], ["loop"], ["fallback", "x"]])
def test_anything_else_is_the_usage_and_no_check(argv, capsys):
    assert health.main(argv) == 2
    assert "usage:" in capsys.readouterr().out


def test_the_command_says_its_line_and_exits_by_it(monkeypatch, capsys):
    monkeypatch.setattr(health, "fallback", lambda: (False, "the fallback hasn't written its file"))
    monkeypatch.setattr(health, "web", lambda port: (True, f"the web UI answered on {port}"))

    assert health.main(["fallback"]) == 1
    assert health.main(["web", "8600"]) == 0
    assert capsys.readouterr().out.splitlines() == ["the fallback hasn't written its file",
                                                    "the web UI answered on 8600"]


def test_compose_checks_the_web_ui_and_the_fallback_and_not_the_loop():
    assert 'test: ["CMD", "python", "-m", "reefarr.health", "web", "8600"]' in \
        _service("reefarr-web")
    assert 'test: ["CMD", "python", "-m", "reefarr.health", "fallback"]' in \
        _service("reefarr-fallback")
    assert "healthcheck:" not in _service("reefarr")
