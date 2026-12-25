"""`reefarr probe-one` reads one request from stdin. Anything that is not a
usable request ends with exit 2, a line on stderr and nothing else, whatever
shape the bad input takes: a wrong type, a JSON nesting deeper than the
interpreter can decode, or a number that is not a clock.

probe_child_main is called in-process, where its return value is the exit
code. Past the check it moves fd 1 and starts an alarm and a memory guard, none
of which belongs in the pytest process, so the tests below replace all of those
with stand-ins that fail loudly (a request that gets that far is the bug).
"""

from __future__ import annotations

import io
import json
import os
import signal

import pytest

from reefarr import manualgrab


@pytest.fixture
def past_the_check(monkeypatch):
    """What probe_child_main does once it has accepted a request, made safe to
    run in the test process and recorded in the returned dict."""
    seen = {"alarm": None, "probed": None}
    real_dup = os.dup

    def fake_dup(fd):
        raise AssertionError("moved fd 1 for a request that is not one")

    monkeypatch.setattr(os, "dup", fake_dup)
    monkeypatch.setattr(os, "dup2", lambda *a: None)
    monkeypatch.setattr(manualgrab, "guard_memory", lambda limit: None)
    monkeypatch.setattr(manualgrab, "answer_probe",
                        lambda url, timeout, credentials_file=None:
                        seen.__setitem__("probed", (url, timeout)) or {"ok": 1})
    monkeypatch.setattr(signal, "SIGALRM", 14, raising=False)
    monkeypatch.setattr(signal, "alarm", lambda n: seen.__setitem__("alarm", n), raising=False)
    seen["real_dup"] = real_dup
    return seen


def _ask(raw: bytes) -> int:
    return manualgrab.probe_child_main(io.BytesIO(raw))


@pytest.mark.parametrize("raw", [
    b"[" * 60000,
    b'{"a":' * 60000,
    b'{"url": "http://x/", "timeout": 5, "lifetime": 1e999}',
    b'{"url": "http://x/", "timeout": 5, "lifetime": -1e999}',
    b'{"url": "http://x/", "timeout": NaN, "lifetime": 20}',
    b'{"url": "http://x/", "timeout": 5, "lifetime": NaN}',
    b'{"url": "http://x/", "timeout": Infinity, "lifetime": 20}',
    b'{"url": "http://x/", "timeout": 1' + b"0" * 400 + b', "lifetime": 20}',
    b'{"url": "http://x/", "timeout": 5, "lifetime": 1' + b"0" * 400 + b"}",
], ids=["nested-array", "nested-object", "lifetime-inf", "lifetime-minus-inf", "timeout-nan",
        "lifetime-nan", "timeout-inf", "timeout-huge-int", "lifetime-huge-int"])
def test_a_request_that_cannot_be_used_exits_2_quietly(past_the_check, capsys, raw):
    assert _ask(raw) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert "no usable request" in err and "Traceback" not in err
    assert past_the_check["probed"] is None


def test_a_good_request_is_probed_and_answered_as_before(past_the_check, monkeypatch, tmp_path):
    answer = tmp_path / "answer"
    with open(answer, "wb") as sink:
        monkeypatch.setattr(os, "dup", lambda fd: past_the_check["real_dup"](sink.fileno()))
        code = _ask(json.dumps({"url": "http://x/", "timeout": 5, "lifetime": 20}).encode())

    assert code == 0
    assert past_the_check["probed"] == ("http://x/", 5)
    assert past_the_check["alarm"] == 21
    assert json.loads(answer.read_bytes()) == {"ok": 1}


def test_a_lifetime_too_long_for_an_alarm_is_the_longest_one(past_the_check, monkeypatch, tmp_path):
    """Finite, so a request; but alarm() takes a C int and raises past it, after
    fd 1 has already been moved."""
    with open(tmp_path / "answer", "wb") as sink:
        monkeypatch.setattr(os, "dup", lambda fd: past_the_check["real_dup"](sink.fileno()))
        code = _ask(b'{"url": "http://x/", "timeout": 5, "lifetime": 1e30}')

    assert code == 0
    assert past_the_check["alarm"] == manualgrab._ALARM_MAX
