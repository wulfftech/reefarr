"""Seinfeld season 3, from the trial's own scores (tests/fixtures/verify_seinfeld_s3.json: the
keyframes' correlation with each still, and each file's subtitles and whole-episode transcript
scored against each description, as numbers only).

Every video in the season is the episode it is named as; the subtitle files beside 3x19, 3x20,
3x21 and 3x22 are each the next episode's (Bazarr's, found by the trial, not fixed). So, as named,
nothing may be called wrong, and those four must be found. Claimed as each other episode in turn,
no file may pass as a match or be said to look like an episode it isn't.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from reefarr.verify import verdict as v

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "verify_seinfeld_s3.json")
                     .read_text(encoding="utf-8"))
NEXT = {19: 20, 20: 21, 21: 22, 22: 23}


def _num(row):
    return {int(k): x for k, x in row.items()}


FILES = {f["id"]: f for f in FIXTURE["files"]}
STILLS = {fid: _num(f["stills"]) for fid, f in FILES.items()}
SUBS = {fid: _num(f["subtitles"]) for fid, f in FILES.items()}
AUDIO = {fid: _num(f["audio"]) for fid, f in FILES.items()}


def _run(claims, *, speech):
    """The season judged twice, as the container does: once to see which files want speech,
    then with the audio of those files alone."""
    first = v.judge_season(claims, STILLS, SUBS, {})
    wanted = {r["file"] for r in first.values() if r["speech"]} if speech else set()
    return v.judge_season(claims, STILLS, SUBS, {fid: AUDIO[fid] for fid in wanted}), wanted


def _right(episode, overall):
    if overall["verdict"] == v.MATCHES:
        return episode not in NEXT
    if overall["verdict"] == v.SUBTITLES_ARE:
        return NEXT.get(episode) == overall["other"]
    return overall["verdict"] == v.CANT_TELL


def test_as_named_with_speech_to_text_19_match_and_the_four_subtitle_files_are_found():
    got, wanted = _run({fid: f["episodes"] for fid, f in FILES.items()}, speech=True)

    assert all(_right(e, r["overall"]) for e, r in got.items())
    said = Counter(r["overall"]["verdict"] for r in got.values())
    assert said == {v.MATCHES: 19, v.SUBTITLES_ARE: 4}
    assert {e: got[e]["overall"]["other"] for e in NEXT} == NEXT
    # speech-to-text for every file whose still isn't sure: 18 of 22 files
    assert len(wanted) == 18
    # 3x19's still can't tell; only its audio says the video is The Limo
    assert got[19]["still"]["verdict"] == v.CANT_TELL
    assert got[19]["overall"]["basis"] == ["audio"]


def test_as_named_with_subtitles_alone_nothing_is_wrong_and_two_cant_tell():
    got, _ = _run({fid: f["episodes"] for fid, f in FILES.items()}, speech=False)

    assert all(_right(e, r["overall"]) for e, r in got.items())
    said = Counter(r["overall"]["verdict"] for r in got.values())
    assert said == {v.MATCHES: 19, v.SUBTITLES_ARE: 2, v.CANT_TELL: 2}
    by_subtitles = sum(1 for r in got.values() if r["overall"]["basis"] == ["subtitles"])
    assert by_subtitles == 12


def _misnamed(speech):
    """Each single-episode file claimed as each other episode, the rest of the season as named."""
    out = Counter()
    for fid, f in FILES.items():
        if len(f["episodes"]) != 1:
            continue
        for wrong in FIXTURE["episodes"]:
            if wrong in f["episodes"]:
                continue
            claims = {other: g["episodes"] for other, g in FILES.items() if other != fid}
            claims = {o: [e for e in eps if e != wrong] for o, eps in claims.items()}
            claims[fid] = [wrong]
            got, _ = _run({o: eps for o, eps in claims.items() if eps}, speech=speech)
            overall = got[wrong]["overall"]
            if overall["verdict"] == v.LOOKS_LIKE:
                out["looks like the right one" if overall["other"] == fid else "WRONG"] += 1
            elif overall["verdict"] == v.MATCHES:
                out["matches by " + "+".join(overall["basis"])] += 1
            else:
                out[overall["verdict"]] += 1
    return out


def test_misnamed_with_speech_to_text_none_passes_and_none_points_wrong():
    out = _misnamed(speech=True)
    assert set(out) <= {"looks like the right one", v.CANT_TELL}
    assert out["looks like the right one"] > 400


def test_misnamed_files_whole_looks_at_a_near_miss_pass_none(monkeypatch):
    """Each misnamed file given the whole look the daemon would: the still it is claimed as, and no
    rival's, scored on every picture of the file, up to the 0.64 a still that is not in a file has
    been seen to reach. Counted as they are, those scores passed some as matches."""
    from reefarr.verify import stills
    from reefarr.verify.daemon import Daemon

    real = v.judge_season

    def looked(claims, raw, *rest):
        raw = {fid: dict(row) for fid, row in raw.items()}
        for fid, episodes in claims.items():
            for e in episodes:
                if e in FILES[fid]["episodes"] or raw[fid].get(e, 1.0) >= 0.64:
                    continue
                entry = {"sweep": stills.SWEEP_VERSION, "swept": {e: [0.64, 1.0]}}
                raw[fid][e] = max(raw[fid][e], Daemon._looks(entry).get(e, [-1.0])[0])
        return real(claims, raw, *rest)

    monkeypatch.setattr(v, "judge_season", looked)
    out = _misnamed(speech=True)
    assert set(out) <= {"looks like the right one", v.CANT_TELL}
    assert out["looks like the right one"] > 400


def test_misnamed_with_subtitles_alone_only_a_subtitle_match_can_pass():
    """Without the audio, a misnamed video whose subtitles agree with the wrong name passes as a
    match by its subtitles, which the page says is all it rests on. Nothing else passes, and
    nothing points at the wrong episode."""
    out = _misnamed(speech=False)
    assert "WRONG" not in out
    assert all(k in ("looks like the right one", v.CANT_TELL, "matches by subtitles") for k in out)
