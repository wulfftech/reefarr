"""A file on 1x03 and 1x04 that holds 1x01 and 1x02, where only 1x02's still is found, in the
second half. It was given to the first of the two rows, whatever half it was in, so the page had the
file going to 1x02 and 1x04."""

from __future__ import annotations

import pytest

import test_verify_daemon as td
from reefarr.verify import verdict as v
from test_verify_daemon import box  # noqa: F401
from test_verify_verdict import _dialogue, _season


def _two(raw):
    files = {f: [f] for f in range(1, 13) if f != 4}
    files[3] = [3, 4]
    return files, {f: row for f, row in raw.items() if f != 4}


def _said(got, kind):
    return [(got[e][kind]["verdict"], got[e][kind]["other"]) for e in (3, 4)]


NO, X2 = (v.CANT_TELL, None), (v.LOOKS_LIKE, 2)


@pytest.mark.parametrize("share, said", [(0.2, [X2, NO]), (0.49, [X2, NO]), (0.5, [NO, X2]),
                                         (0.8, [NO, X2]), (1.0, [NO, X2])])
def test_a_lone_still_goes_to_the_row_of_the_half_it_is_in(share, said):
    files, raw = _two(_season(f3_3=0.30, f3_4=0.30, f3_2=0.96, f2_2=0.30))
    got = v.judge_season(files, raw, {}, {}, where={"still": {3: {2: share, 3: 0.1, 4: 0.9}}})
    assert _said(got, "still") == said


@pytest.mark.parametrize("share, said", [(0.25, [X2, NO]), (0.75, [NO, X2])])
def test_so_does_audio_that_names_one_episode(share, said):
    files = {f: [f] for f in range(1, 13) if f != 4}
    files[3] = [3, 4]
    audio = _dialogue(files, {3: {3: 0.1, 4: 0.1, 2: 0.9}, 2: {2: 0.1}})
    got = v.judge_season(files, {}, {}, audio, where={"audio": {3: {2: share}}})
    assert _said(got, "audio") == said


def test_an_accuser_for_each_is_in_episode_order_wherever_they_are():
    files, raw = _two(_season(f3_3=0.30, f3_4=0.30, f3_1=0.93, f3_2=0.96, f1_1=0.30, f2_2=0.30))
    got = v.judge_season(files, raw, {}, {}, where={"still": {3: {1: 0.8, 2: 0.2}}})
    assert _said(got, "still") == [(v.LOOKS_LIKE, 1), (v.LOOKS_LIKE, 2)]


def test_of_two_in_one_part_of_three_the_stronger_is_named():
    z = {3: 0.0, 4: 0.0, 5: 0.0, 1: 12.0, 2: 10.0}
    got = {own: v.judge(z, own, {3, 4, 5} - {own}, where={1: 0.5, 2: 0.4})["other"] for own in (3, 4, 5)}
    assert got == {3: None, 4: 1, 5: None}


def _double(box):  # noqa: F811
    """File 903 is on 1x03 and 1x04, and runs both."""
    rows, files = box.sonarr.episode_rows, box.sonarr.episode_files
    box.sonarr.episode_rows = lambda sid, images=False: [
        {**r, "runtime": 10, **({"episodeFileId": 903} if r["episodeNumber"] == 4 else {})}
        for r in rows(sid, images)]
    box.sonarr.episode_files = lambda sid: [
        {**f, "mediaInfo": {"runTime": "21:00" if f["id"] == 903 else "10:30"}} for f in files(sid)]


@pytest.mark.parametrize("first, said", [(True, ["1x06", None]), (False, [None, "1x06"])])
def test_a_check_says_which_half_the_dialogue_is_in(box, first, said):  # noqa: F811
    box.sonarr.no_still = set(range(1, 9))
    _double(box)
    heard = box.service.post
    noise = "quux " * 60
    other = f"{td._dialogue(6)} " * 8

    def post(url, audio, timeout):
        got = heard(url, audio, timeout)
        if audio.read_text(encoding="utf-8") == "3":
            pad = "quux " * len(other.split())
            got.json = lambda: {"text": other + pad if first else pad + other, "language": "en"}
        elif audio.read_text(encoding="utf-8") == "6":
            got.json = lambda: {"text": noise, "language": "en"}
        return got
    box.d.post = post
    td._ask(box, "77:1")
    td._until_idle(box.d)
    eps = td._episodes(box)
    assert [eps[i]["other"] for i in ("1x03", "1x04")] == said


def test_a_stills_place_is_its_moment_over_the_files_length():
    from reefarr.verify.daemon import Season
    s = object.__new__(Season)
    s.files = {1: {"seconds": 1000.0}, 2: {"seconds": None}}
    s.times = {1: {7: 250.0, 8: None}, 2: {7: 3.0}}
    s.halves = {1: ({7: 0.1, 8: 0.4}, {7: 0.3, 8: 0.2})}
    assert s.where() == {"still": {1: {7: 0.25}}, "audio": {1: {7: 0.75, 8: 0.25}}}
