"""The speech-to-text service (stt/server.py), over real HTTP on a free port with the model faked.

It answers OpenAI's transcription call with what the model heard, refuses what isn't an upload of
audio it can take (too big, no file, a language that isn't a code), keeps nothing it was sent, and
turns a GPU failure into a 503 that drops the model so the next request loads it again.
"""

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "stt_server", Path(__file__).resolve().parent.parent / "stt" / "server.py")
server = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(server)


class FakeModel:
    def __init__(self, fail=None):
        self.fail = fail
        self.paths = []

    def transcribe(self, path, beam_size, vad_filter, language):
        self.paths.append((path, Path(path).read_bytes(), language))
        if self.fail:
            raise self.fail
        segments = [SimpleNamespace(text=" Hello, Newman. "), SimpleNamespace(text="Hello, Jerry.")]
        return iter(segments), SimpleNamespace(language="en", language_probability=0.9964,
                                               duration=120.04)


@pytest.fixture
def service(monkeypatch):
    whisper = server.Whisper()
    model = FakeModel()
    loads = []

    def load():
        loads.append(1)
        whisper.model = model

    monkeypatch.setattr(whisper, "_load", load)
    monkeypatch.setattr(server, "WHISPER", whisper)
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{httpd.server_address[1]}", model=model,
                          whisper=whisper, loads=loads)
    httpd.shutdown()
    httpd.server_close()


def _post(url, fields, path="/v1/audio/transcriptions", content_type=None):
    b = uuid.uuid4().hex
    body = b""
    for name, value in fields.items():
        if name == "file":
            body += (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.ogg\"\r\n"
                     "Content-Type: audio/ogg\r\n\r\n").encode() + value + b"\r\n"
        else:
            body += f"--{b}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
    body += f"--{b}--\r\n".encode()
    request = urllib.request.Request(url + path, data=body, headers={
        "Content-Type": content_type or f"multipart/form-data; boundary={b}"})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_it_answers_with_what_the_model_heard_and_keeps_nothing(service):
    status, got = _post(service.url, {"model": "small", "file": b"OggS audio"})
    assert status == 200
    assert got == {"text": "Hello, Newman. Hello, Jerry.", "language": "en",
                   "language_probability": 0.996, "duration": 120.0, "seconds": got["seconds"]}
    ((path, sent, language),) = service.model.paths
    assert sent == b"OggS audio" and language is None
    assert not Path(path).exists()


def test_the_model_is_loaded_on_first_use_and_kept(service):
    _post(service.url, {"file": b"a"})
    _post(service.url, {"file": b"b"})
    assert service.loads == [1]


def test_a_language_code_is_passed_on_and_anything_else_refused(service):
    assert _post(service.url, {"file": b"a", "language": "en"})[0] == 200
    assert service.model.paths[-1][2] == "en"
    assert _post(service.url, {"file": b"a", "language": "en; rm"}) == (
        400, {"error": "language has to be a code like en"})


@pytest.mark.parametrize("fields, said", [
    ({"model": "small"}, "no file in the form"),
    ({"file": b""}, "no file in the form"),
])
def test_a_form_with_no_audio_is_refused(service, fields, said):
    assert _post(service.url, fields) == (400, {"error": said})


def test_audio_that_isnt_a_form_is_refused(service):
    assert _post(service.url, {"file": b"a"}, content_type="audio/ogg") == (
        400, {"error": "send the audio as multipart form data"})


def test_an_upload_past_the_cap_is_refused_before_it_is_read(service, monkeypatch):
    monkeypatch.setattr(server, "MAX_BYTES", 100)
    assert _post(service.url, {"file": b"x" * 200}) == (413, {"error": "the audio has to be under 0 MB"})
    assert service.model.paths == []


def test_a_gpu_failure_is_a_503_and_the_model_is_loaded_again_next_time(service):
    service.model.fail = RuntimeError("CUDA failed with error unknown error")
    assert _post(service.url, {"file": b"a"}) == (503, {"error": "the GPU failed"})
    assert service.whisper.model is None
    service.model.fail = None
    assert _post(service.url, {"file": b"a"})[0] == 200
    assert service.loads == [1, 1]


def test_audio_the_model_cant_read_is_a_400_and_the_model_is_kept(service):
    service.model.fail = ValueError("Invalid data found when processing input")
    assert _post(service.url, {"file": b"a"}) == (400, {"error": "the audio couldn't be read"})
    assert service.whisper.model is service.model


def test_the_model_is_dropped_once_nothing_has_asked_for_a_while(service):
    _post(service.url, {"file": b"a"})
    used = service.whisper.used
    assert service.whisper.unload_if_idle(used + server.IDLE_SECONDS - 1) is False
    assert service.whisper.model is service.model
    # a second past it: used + IDLE_SECONDS - used can come out just under IDLE_SECONDS
    assert service.whisper.unload_if_idle(used + server.IDLE_SECONDS + 1) is True
    assert service.whisper.model is None
    assert service.whisper.unload_if_idle(used + 10 * server.IDLE_SECONDS) is False
    # and the next request loads it again
    assert _post(service.url, {"file": b"a"})[0] == 200
    assert service.loads == [1, 1]


def test_health_and_nothing_else(service):
    with urllib.request.urlopen(service.url + "/health", timeout=10) as answer:
        assert json.loads(answer.read()) == {"ok": True, "model": "small", "loaded": False}
    assert _post(service.url, {"file": b"a"}, path="/v1/other")[0] == 404
