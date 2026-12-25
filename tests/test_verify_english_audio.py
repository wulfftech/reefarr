"""Speech-to-text hears a file's English track, and another language's transcript is no evidence: a
release with a dub first was scored as it came against the English descriptions."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from reefarr.verify import state, stt
from reefarr.verify import verdict as v
from test_verify_daemon import _ask, _dialogue, _episodes, _until_idle, box  # noqa: F401


def _a(language=None, title="", **marks):
    tags = {**({"language": language} if language else {}), **({"title": title} if title else {})}
    return {"codec_type": "audio", "tags": tags, "disposition": marks}


def _probed(streams):
    return SimpleNamespace(stdout=json.dumps({"streams": streams}).encode())


@pytest.mark.parametrize("streams, heard", [
    ([_a("fre"), _a("eng")], (1, True)),
    ([_a("eng"), _a("fre")], (0, True)),
    ([_a("fre"), _a("en-US")], (1, True)),
    ([_a("fre"), _a("ENG")], (1, True)),
    ([_a("eng", "Director's Commentary"), _a("eng")], (1, True)),
    ([_a("eng", comment=1), _a("eng", visual_impaired=1), _a("fre"), _a("eng")], (3, True)),
    # a French release with an English commentary
    ([_a("fre"), _a("eng", comment=1)], (0, False)),
    ([_a("eng", comment=1), _a("fre")], (1, False)),
    ([_a("fre"), _a("ger")], (0, False)),
    ([_a()], (0, False)),
    ([{"codec_type": "audio"}, _a("eng")], (1, True)),
    # not told apart by the file's other streams
    ([{"codec_type": "video"}, _a("fre"), _a("eng")], (1, True)),
    ([_a("eng", comment=1)], (0, False)),
    ([], (0, False)),
])
def test_the_stream_heard_is_the_first_english_one_that_is_the_episode(streams, heard):
    assert stt.track("/a.mkv", lambda command, timeout: _probed(streams)) == heard


@pytest.mark.parametrize("answer", [
    SimpleNamespace(stdout=b""), SimpleNamespace(stdout=b"not json"), SimpleNamespace(stdout=b"[1]"),
    SimpleNamespace(stdout=b'{"streams": [5]}'), SimpleNamespace(stdout=b'{"streams": null}'),
    subprocess.TimeoutExpired("ffprobe", 1), FileNotFoundError()])
def test_a_file_that_cant_be_read_is_left_for_the_cut_to_say(answer):
    def run(command, timeout):
        if isinstance(answer, BaseException):
            raise answer
        return answer
    assert stt.track("/a.mkv", run) == (0, False)


def _check(box, streams, language):  # noqa: F811
    """A check of episode 2's file with these streams, whose first Whisper hears as `language`."""
    box.sonarr.no_still = {2}
    run, cut, heard = box.d.run, box.service.cut, box.service.post
    maps, told = [], []

    def probe(command, timeout, data=None):
        if command[0] == "ffprobe" and "a" in command and "S01E02" in command[-1]:
            return _probed(streams)
        return run(command, timeout, data)

    def cutting(command, timeout):
        if "S01E02" in command[command.index("-i") + 1]:
            maps.append(command[command.index("-map") + 1])
        return cut(command, timeout)

    def post(url, audio, timeout, asked=None):
        got = heard(url, audio, timeout)
        if audio.read_text(encoding="utf-8") == "2":
            told.append(asked)
            if maps[-1] == "0:a:0" and language != "en":
                # a dub: some other episode's names in it
                got.json = lambda: {"text": _dialogue(3), "language": language}
        return got

    box.d.run, box.d.stt_run, box.d.post = probe, cutting, post
    _ask(box, "77:1")
    _until_idle(box.d)
    return _episodes(box)["1x02"], maps, told


def test_a_release_with_a_dub_first_is_judged_by_its_english_track(box):  # noqa: F811
    row, maps, told = _check(box, [_a("fre"), _a("eng")], "fr")
    assert (row["verdict"], maps, told) == (v.MATCHES, ["0:a:1"], ["en"])


def test_a_file_in_another_language_is_no_evidence_and_says_so(box):  # noqa: F811
    row, maps, told = _check(box, [_a("fre")], "fr")
    assert (row["verdict"], row["audio"]) == (v.CANT_TELL, None)
    assert row["audio_said"] and maps == ["0:a:0"] and told == [None]
    assert not state.transcript_path(box.d.cfg.verify_file, 902, 1002).exists()
    # and it isn't a service that failed
    assert state.read_results(state.results_path(box.d.cfg.verify_file, 77))["seasons"][1]["stt"] == "used"


@pytest.mark.parametrize("language", ["en", None])
def test_a_track_with_no_tag_is_heard_and_counts_unless_it_is_another_language(box, language):  # noqa: F811
    heard = box.service.post

    def post(url, audio, timeout):
        got = heard(url, audio, timeout)
        said = got.json()["text"]
        got.json = lambda: {"text": said, "language": language}
        return got
    box.service.post = post
    row, _, told = _check(box, [_a()], "en")
    assert row["verdict"] == v.MATCHES and told == [None]


def test_the_service_is_told_the_language_only_where_it_is_known(tmp_path, monkeypatch):
    import requests
    sent = []
    monkeypatch.setattr(requests, "post", lambda url, files, data, timeout: sent.append(data), raising=False)
    (tmp_path / "a.ogg").write_bytes(b"OggS")
    stt._post("http://stt.test", tmp_path / "a.ogg", 5)
    stt._post("http://stt.test", tmp_path / "a.ogg", 5, "en")
    assert "language" not in sent[0] and sent[1]["language"] == "en"
