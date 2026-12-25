"""What a failed series' row says when what raised is a network error.

requests quotes the URL it asked in the message of every exception it raises:
"500 Server Error: Internal Server Error for url: http://sonarr-internal.lan:8989/
sonarr/api/v3/episode?seriesId=1", or urllib3's "HTTPConnectionPool(host='...',
port=8989): Max retries exceeded". The row is drawn on the tracked-series page,
which has no login, and copied into .status.json. So the message of a network
error is never shown, wherever it came from: the type, and the HTTP status when
something answered, and nothing else. web._sonarr_failed and manage._sonarr_failed
make the same choice for the pages that say Sonarr failed.

What is a network error is decided by shape and not by class: every exception
requests raises carries a `response` slot (None when nothing answered), and so
does anything else that was answered over HTTP. The suite stubs `requests` out
whole (conftest), so the shape is built by hand for the tests that must run
everywhere and the real classes are used, where installed, to prove the shape is
what requests really gives.
"""

from __future__ import annotations

import importlib
import logging
import sys
import types

import pytest
from test_run_carries_on_past_a_failed_series import _runner

from reefarr import statuscache

HOST = "sonarr-internal.lan"
URL = f"http://{HOST}:8989/sonarr/api/v3/episode?seriesId=1"
# what must not survive on the row or in the status file it is copied into (both are the
# page's: it has no login). The log is the operator's own and says the host and the path,
# but never the userinfo, the query or the fragment: see LOGGED_OUT.
GIVENS = (HOST, "8989", "/sonarr", "api/v3", "seriesId")
LOGGED_OUT = ("seriesId", "hunter2", "SECRETKEY", "FRAGSECRET")


def _shaped(name: str, message: str, status=None) -> Exception:
    """An exception with requests' shape and none of its dependencies."""
    exc = type(name, (Exception,), {})(message)
    exc.request = None
    exc.response = None if status is None else types.SimpleNamespace(status_code=status, url=URL)
    return exc


def _real_requests_exceptions():
    """The real requests.exceptions, or None where requests isn't installed.
    conftest replaces `requests` for the whole suite, so this takes the stub out
    for the length of one import; see helpers.real_pyyaml, which does the same
    for PyYAML."""
    stubbed = {name: mod for name, mod in sys.modules.items()
               if name == "requests" or name.startswith("requests.")}
    for name in stubbed:
        del sys.modules[name]
    try:
        return importlib.import_module("requests.exceptions")
    except ModuleNotFoundError:
        return None
    finally:
        for name in [n for n in sys.modules if n == "requests" or n.startswith("requests.")]:
            del sys.modules[name]
        sys.modules.update(stubbed)


RQ = _real_requests_exceptions()
needs_requests = pytest.mark.skipif(RQ is None, reason="requests isn't installed")


def _real_http_error(status: int) -> Exception:
    response = types.SimpleNamespace(status_code=status, url=URL)
    return RQ.HTTPError(f"{status} Server Error: Internal Server Error for url: {URL}", response=response)


def _refused() -> str:
    return (f"HTTPConnectionPool(host='{HOST}', port=8989): Max retries exceeded with url: "
            "/sonarr/api/v3/series (Caused by NewConnectionError('Failed to establish a new connection'))")


SHAPED = [
    pytest.param(lambda: _shaped("HTTPError", f"500 Server Error for url: {URL}", 500),
                 "failed: HTTPError: HTTP 500", id="shaped-http-500"),
    pytest.param(lambda: _shaped("HTTPError", f"404 Client Error: Not Found for url: {URL}", 404),
                 "failed: HTTPError: HTTP 404", id="shaped-http-404"),
    pytest.param(lambda: _shaped("ConnectionError", _refused()),
                 "failed: ConnectionError", id="shaped-refused"),
    pytest.param(lambda: _shaped("ReadTimeout", f"Read timed out. (read timeout=30) {URL}"),
                 "failed: ReadTimeout", id="shaped-timeout"),
]

REAL = [
    pytest.param(lambda: _real_http_error(500), "failed: HTTPError: HTTP 500",
                 id="real-http-500", marks=needs_requests),
    pytest.param(lambda: RQ.ConnectionError(_refused()), "failed: ConnectionError",
                 id="real-refused", marks=needs_requests),
    pytest.param(lambda: RQ.ConnectTimeout(_refused()), "failed: ConnectTimeout",
                 id="real-connect-timeout", marks=needs_requests),
    pytest.param(lambda: RQ.ReadTimeout(f"Read timed out. {URL}"), "failed: ReadTimeout",
                 id="real-read-timeout", marks=needs_requests),
    pytest.param(lambda: RQ.SSLError(f"certificate verify failed {URL}"), "failed: SSLError",
                 id="real-ssl", marks=needs_requests),
    pytest.param(lambda: RQ.TooManyRedirects(f"Exceeded 30 redirects {URL}"),
                 "failed: TooManyRedirects", id="real-redirects", marks=needs_requests),
    pytest.param(lambda: RQ.InvalidURL(f"Invalid URL {URL!r}: No host supplied"),
                 "failed: InvalidURL", id="real-invalid-url", marks=needs_requests),
    pytest.param(lambda: RQ.MissingSchema(f"Invalid URL {URL!r}: No scheme supplied"),
                 "failed: MissingSchema", id="real-missing-schema", marks=needs_requests),
    pytest.param(lambda: RQ.ChunkedEncodingError(f"Connection broken for {URL}"),
                 "failed: ChunkedEncodingError", id="real-chunked", marks=needs_requests),
    # what a proxy's login page answered with: no URL in it, and still just a type
    pytest.param(lambda: RQ.JSONDecodeError("Expecting value", "<html>", 0),
                 "failed: JSONDecodeError", id="real-not-json", marks=needs_requests),
]


@pytest.mark.parametrize("make, row", SHAPED + REAL)
def test_a_network_error_is_its_type_and_status_and_never_its_message(tmp_path, caplog, make, row):
    what = make()
    runner, ran = _runner(tmp_path, [1, 2], {1: what})
    caplog.set_level(logging.DEBUG, logger="reefarr.runner")

    with pytest.raises(type(what)) as raised:
        runner.run()

    assert raised.value is what
    assert ran == [1, 2], "a network error out of a source is still one series failing"
    assert runner.status.get(1)["skip_reason"] == row
    # every place the row goes: the page's file, and the log
    on_disk = (tmp_path / "status.json").read_text(encoding="utf-8")
    assert statuscache.StatusStore(tmp_path / "status.json").get(1)["skip_reason"] == row
    for given in GIVENS:
        assert given not in on_disk
    lines = [r.getMessage() for r in caplog.records if r.name == "reefarr.runner"
             and r.levelno >= logging.ERROR]
    kind = row.removeprefix("failed: ").split(":")[0]
    assert any("tvdb 1" in m and kind in m for m in lines)
    # the log names the host that failed, and never what an address keeps a secret in
    if HOST in str(what):
        assert any("tvdb 1" in m and HOST in m for m in lines)
    for given in LOGGED_OUT:
        assert given not in caplog.text


def test_something_other_than_requests_that_was_answered_over_http_is_held_to_the_same(tmp_path, caplog):
    # a client library of some other source: the `response` slot is the shape
    what = _shaped("ClientError", f"403 Forbidden {URL}", 403)
    runner, ran = _runner(tmp_path, [1, 2], {1: what})
    caplog.set_level(logging.DEBUG, logger="reefarr.runner")

    with pytest.raises(type(what)):
        runner.run()

    assert ran == [1, 2]
    assert runner.status.get(1)["skip_reason"] == "failed: ClientError: HTTP 403"
    for given in LOGGED_OUT:
        assert given not in caplog.text
    assert HOST in caplog.text


def test_the_log_names_the_host_and_never_the_userinfo_the_query_or_the_fragment(tmp_path, caplog):
    # what a requests error for a Sonarr on an address with a login and a key parameter reads like
    address = f"http://alice:hunter2@{HOST}:8989/sonarr/api/v3/episode?apikey=SECRETKEY&seriesId=1#FRAGSECRET"
    what = _shaped("HTTPError", f"500 Server Error: Internal Server Error for url: {address}", 500)
    runner, _ = _runner(tmp_path, [1, 2], {1: what})
    caplog.set_level(logging.DEBUG, logger="reefarr.runner")

    with pytest.raises(type(what)):
        runner.run()

    lines = [r.getMessage() for r in caplog.records if r.name == "reefarr.runner"
             and r.levelno >= logging.ERROR and "tvdb 1" in r.getMessage()]
    assert lines and f"{HOST}:8989/sonarr/api/v3/episode" in lines[0]
    for given in LOGGED_OUT + ("alice",):
        assert given not in caplog.text
    # and the row, which is the page's, still holds back the whole address
    row = runner.status.get(1)["skip_reason"]
    assert row == "failed: HTTPError: HTTP 500"
    for given in GIVENS:
        assert given not in row


@pytest.mark.parametrize("status", ["500", 500.0, None, object()], ids=["str", "float", "none", "object"])
def test_a_status_that_is_not_a_number_is_not_said(tmp_path, status):
    what = _shaped("HTTPError", f"oops {URL}")
    what.response = types.SimpleNamespace(status_code=status)
    runner, _ = _runner(tmp_path, [1], {1: what})

    with pytest.raises(type(what)):
        runner.run()

    assert runner.status.get(1)["skip_reason"] == "failed: HTTPError"


def test_an_exception_whose_response_cannot_be_read_says_only_its_type(tmp_path):
    # run()'s handler can't raise, and what it can't read it doesn't quote
    class Odd(Exception):
        @property
        def response(self):
            raise RuntimeError("not today")

    runner, ran = _runner(tmp_path, [1, 2], {1: Odd(f"see {URL}")})

    with pytest.raises(Odd):
        runner.run()

    assert ran == [1, 2]
    assert runner.status.get(1)["skip_reason"] == "failed: Odd"


@pytest.mark.parametrize("what", [
    RuntimeError(f"a bug that names {URL}"),
    TypeError("replace() argument 1 must be str, not bool"),
], ids=["names-an-address", "no-response-slot"])
def test_anything_that_is_not_a_network_error_keeps_its_message(tmp_path, what):
    # the redactions of the earlier work are unchanged, and so is what they leave
    runner, _ = _runner(tmp_path, [1], {1: what})

    with pytest.raises(type(what)):
        runner.run()

    assert runner.status.get(1)["skip_reason"] == f"failed: {type(what).__name__}: {what}"
