"""A file's audio cut small and sent to the speech-to-text service (reefarr/verify/stt.py).

ffmpeg and the service are faked. Whatever goes wrong is an SttError in a few words, and none of
them carries the service's address.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from reefarr.verify import stt

URL = "http://192.0.2.10:8610"


def test_the_first_audio_stream_is_cut_to_16khz_mono_opus(tmp_path):
    seen = []

    def run(command, timeout):
        seen.append(command)
        open(command[-1], "wb").write(b"OggS")
        return SimpleNamespace(returncode=0)

    stt.cut("/tv/Seinfeld/03x01.mkv", tmp_path / "a.ogg", run)
    (command,) = seen
    assert command[command.index("-map") + 1] == "0:a:0"
    assert command[command.index("-ac") + 1] == "1"
    assert command[command.index("-ar") + 1] == "16000"
    assert command[command.index("-c:a") + 1] == "libopus"
    assert command[command.index("-b:a") + 1] == "24k"


@pytest.mark.parametrize("answer, said", [
    (SimpleNamespace(returncode=1), "ffmpeg couldn't cut its audio (is there an audio stream?)"),
    (SimpleNamespace(returncode=0), "ffmpeg couldn't cut its audio (is there an audio stream?)"),
    (subprocess.TimeoutExpired("ffmpeg", 1), "cutting the audio took too long"),
    (FileNotFoundError(), "ffmpeg couldn't run (FileNotFoundError)"),
])
def test_audio_that_cant_be_cut_is_said(tmp_path, answer, said):
    def run(command, timeout):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    with pytest.raises(stt.SttError) as refused:
        stt.cut("/a.mkv", tmp_path / "a.ogg", run)
    assert str(refused.value) == said


class _Answer:
    def __init__(self, status=200, body=None, content=b"{}"):
        self.status_code = status
        self._body = body
        self.content = content

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def test_the_transcript_and_its_language_come_back(tmp_path):
    asked = []

    def post(url, audio, timeout):
        asked.append((url, audio, timeout))
        return _Answer(body={"text": "  Hello, Newman.  ", "language": "en"})

    got = stt.transcribe(URL, tmp_path / "a.ogg", post)

    assert got == {"text": "Hello, Newman.", "language": "en"}
    assert asked == [(URL, tmp_path / "a.ogg", stt.TRANSCRIBE_TIMEOUT)]


@pytest.mark.parametrize("language", [None, 5, "e n", "<script>", "x" * 9])
def test_a_language_that_isnt_one_is_none(tmp_path, language):
    got = stt.transcribe(URL, tmp_path / "a.ogg",
                         lambda *a: _Answer(body={"text": "hi", "language": language}))
    assert got["language"] is None


@pytest.mark.parametrize("answer, said", [
    (ConnectionError(f"refused by {URL}"), "the speech-to-text service didn't answer (ConnectionError)"),
    (_Answer(status=503), "the speech-to-text service said 503"),
    (_Answer(body=ValueError("not json")), "the speech-to-text service's answer isn't one"),
    (_Answer(body=["text"]), "the speech-to-text service's answer isn't one"),
    (_Answer(body={"text": 5}), "the speech-to-text service's answer isn't one"),
    (_Answer(body={"text": "x"}, content=b"x" * (stt.ANSWER_BYTES + 1)),
     "the speech-to-text service's answer is too big to be a transcript"),
])
def test_whatever_goes_wrong_is_said_without_the_address(tmp_path, answer, said):
    def post(url, audio, timeout):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    with pytest.raises(stt.SttError) as refused:
        stt.transcribe(URL, tmp_path / "a.ogg", post)
    assert str(refused.value) == said
    assert "192.168" not in str(refused.value)
