"""Uploads to the speech-to-text service are read one at a time, and a client gone quiet lets the
next one in. They were each read into memory while they waited: about four of 200 MB passed the
container's 4 GB and the service was killed."""

from __future__ import annotations

import socket
import threading
import time

import pytest

from test_stt_service import _post, server, service  # noqa: F401

HEAD = ("POST /v1/audio/transcriptions HTTP/1.1\r\nHost: x\r\nContent-Length: 5000\r\n"
        "Content-Type: multipart/form-data; boundary=b\r\n\r\n").encode()


def _quiet_client(url):
    """One that sends its headers and none of its audio."""
    host, port = url.removeprefix("http://").split(":")
    client = socket.create_connection((host, int(port)), timeout=10)
    client.sendall(HEAD)
    return client


def _until(true):
    end = time.monotonic() + 10
    while not true():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_a_second_upload_is_not_read_until_the_first_is_answered(service, monkeypatch):  # noqa: F811
    read, begun, go = [], threading.Event(), threading.Event()
    form, transcribe = server.form, service.model.transcribe
    monkeypatch.setattr(server, "form", lambda kind, body: read.append(1) or form(kind, body))

    def held(*args, **kw):
        begun.set()
        assert go.wait(10)
        return transcribe(*args, **kw)
    service.model.transcribe = held
    answers = []
    posts = [threading.Thread(target=lambda: answers.append(_post(service.url, {"file": b"a"})[0]))
             for _ in range(3)]
    posts[0].start()
    assert begun.wait(10)
    for p in posts[1:]:
        p.start()
    time.sleep(0.3)
    try:
        assert read == [1]
    finally:
        go.set()
        for p in posts:
            p.join(10)
    assert answers == [200, 200, 200] and len(read) == 3


def test_a_client_gone_quiet_is_dropped_and_the_next_is_heard(service, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server.Handler, "timeout", 0.3)
    with _quiet_client(service.url) as client:
        _until(lambda: not server.SLOT._value)
        assert _post(service.url, {"file": b"a"})[0] == 200
        assert client.recv(100) == b"", "dropped with no answer"


def test_the_limit_is_on_the_handler():
    assert server.Handler.timeout == server.QUIET_SECONDS <= 120


def test_health_answers_while_an_upload_is_waited_for(service):  # noqa: F811
    import urllib.request
    with _quiet_client(service.url):
        _until(lambda: not server.SLOT._value)
        with urllib.request.urlopen(service.url + "/health", timeout=5) as answer:
            assert answer.status == 200


@pytest.fixture(autouse=True)
def slot(monkeypatch):
    monkeypatch.setattr(server, "SLOT", threading.Semaphore(1))
