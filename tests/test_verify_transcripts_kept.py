"""Which kept transcript a check reads: one made the way it would make one now, only where it
listens to its files at all, and never an empty one."""

from __future__ import annotations

from types import SimpleNamespace

from reefarr.verify import state, stt
from reefarr.verify import verdict as v
from test_verify_daemon import _ask, _dialogue, _episodes, _until_idle, box  # noqa: F401


def _path(box, n):  # noqa: F811
    return state.transcript_path(box.d.cfg.verify_file, 900 + n, 1000 + n)


def _keep_all(box, said_by):  # noqa: F811
    for n in range(1, 9):
        state.write_transcript(_path(box, n), _dialogue(said_by(n)))


def test_a_check_that_does_not_listen_reads_no_kept_transcript(box):  # noqa: F811
    box.sonarr.no_still = {2}
    _keep_all(box, lambda n: n)
    _ask(box, "77:1/s")
    _until_idle(box.d)
    eps = _episodes(box)
    assert all(e["audio"] is None for e in eps.values()) and eps["1x02"]["verdict"] == v.CANT_TELL
    got = state.read_results(state.results_path(box.d.cfg.verify_file, 77))["seasons"][1]
    assert got["stt"] == "off" and got["methods"] == ["still"]


def test_a_transcript_made_another_way_is_not_read(box, monkeypatch):  # noqa: F811
    """One of another language's track says a right file is wrong at every check."""
    box.sonarr.no_still = {2}
    with monkeypatch.context() as m:
        m.setattr(stt, "HEARD", "a1-any-tiny")
        _keep_all(box, lambda n: n % 8 + 1)
    _ask(box, "77:1")
    _until_idle(box.d)
    assert _episodes(box)["1x02"]["verdict"] == v.MATCHES
    assert sorted(box.service.heard) == list(range(1, 9))


def test_an_empty_transcript_is_neither_kept_nor_evidence(box):  # noqa: F811
    box.sonarr.no_still = {2}
    heard, silent = box.service.post, [True]

    def post(url, audio, timeout):
        got = heard(url, audio, timeout)
        if silent[0] and audio.read_text(encoding="utf-8") == "2":
            return SimpleNamespace(status_code=200, content=b"x", json=lambda: {"text": " "})
        return got
    box.d.post = post
    _ask(box, "77:1")
    _until_idle(box.d)
    row = _episodes(box)["1x02"]
    assert (row["verdict"], row["audio"]) == (v.CANT_TELL, None) and row["audio_said"]
    assert not _path(box, 2).exists() and _path(box, 1).exists()
    # listened to again, and it alone
    silent[0], before = False, len(box.service.heard)
    _ask(box, "77:1")
    _until_idle(box.d)
    assert box.service.heard[before:] == [2]
    assert _episodes(box)["1x02"]["verdict"] == v.MATCHES


def test_an_empty_one_kept_from_before_is_not_read(box):  # noqa: F811
    box.sonarr.no_still = {2}
    state.write_transcript(_path(box, 2), "")
    _ask(box, "77:1")
    _until_idle(box.d)
    assert 2 in box.service.heard and _episodes(box)["1x02"]["verdict"] == v.MATCHES
