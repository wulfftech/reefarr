"""A reason is cut once: every cut of it after the first takes it as it is.

What yt-dlp said about a failed probe is cut to 300 characters by
sources.base.failure_reason, which makes it, and then again by each thing it
passes through on its way to a page: the grab look-up's child writes it into its
answer and the parent reads it back (manualgrab._parse_answer), and the probe
cache keeps it and reads it back (probecache.clean_reason). Each of them cuts to
the same limit (statefile.REASON_CHARS) in the same way (statefile.cut): the text
and the ellipsis that says it was cut come to at most the limit, so a reason that
one of them cut is never longer than the next allows, and goes through it as it
is. A cut that kept the limit and put its ellipsis after it would make a text one
character longer than every later cut takes, and a later cut that is bare takes
the ellipsis off and leaves a word broken where nothing says it was.

The row of a series that raised (Runner._series_failed) and Sonarr's reasons for
turning an add down (manage._add_refused) are cut by the same rule.

The limit is written out as 300 in here and not read off the constant, so a limit
that moves is seen.
"""

from __future__ import annotations

import json
import logging
import types

import pytest
from yt_dlp.utils import DownloadError

from reefarr import manage, manualgrab, statefile
from reefarr.probecache import ProbeCache, clean_reason
from reefarr.sources.base import failure_reason, says_drm, unusable_phrase

from test_run_carries_on_past_a_failed_series import _runner

VIDEO = "https://www.youtube.com/watch?v=x14GvmeM1hk"
# yt-dlp's words for a refusal, run on to 500 characters
SAID = ("The uploader has not made this video available in your country. " * 8)[:500]


def _refusal(said: str = SAID) -> str:
    """failure_reason of a refusal as yt-dlp dresses one."""
    return failure_reason(DownloadError(f"ERROR: [youtube] x14GvmeM1hk: {said}"), VIDEO)


# ── the seam that showed it: the grab look-up's child and its parent ─────────


def test_a_long_refusal_reaches_the_grab_page_as_failure_reason_cut_it(monkeypatch):
    """The child's half (answer_probe) and the parent's (_parse_answer), with the
    JSON between them that the pipe carries."""
    reason = _refusal()
    monkeypatch.setattr("reefarr.sources.base.probe_or_reason",
                        lambda url, extra=None, timeout=None: (None, reason))

    answer = manualgrab.answer_probe(VIDEO, 5)
    info, stored, shown = manualgrab._parse_answer(json.dumps(answer).encode())

    assert info is None and stored == {}
    assert shown == reason
    assert shown.endswith("…") and len(shown) == 300


# ── every cut of a reason, against every other ──────────────────────────────


def _answered(text: str) -> str:
    """What the grab page is given when the child's answer carries `text`."""
    return manualgrab._parse_answer(json.dumps({"info": None, "stored": {}, "reason": text}).encode())[2]


CUTS = {
    "failure_reason": lambda text: failure_reason(DownloadError(text)),
    "clean_reason": clean_reason,
    "ProbeCache.reason": lambda text: ProbeCache.reason({"failed": True, "reason": text}),
    "the grab look-up's answer": _answered,
}


def _text(length: int, space_at: int | None) -> str:
    """`length` characters with a space at `space_at`, where that is inside the
    text: what failure_reason makes never starts or ends with one, and a space
    at the end is its tidying's to take off, not the cut's."""
    text = "x" * length
    if space_at is not None and space_at < length - 1:
        text = text[:space_at] + " " + text[space_at + 1:]
    return text


@pytest.mark.parametrize("space_at", [None, 297, 298, 299], ids=lambda n: f"space at {n}")
@pytest.mark.parametrize("length", [1, 299, 300, 301, 302, 500, 5000])
def test_every_cut_of_a_reason_is_the_same_cut(length, space_at):
    """Over texts either side of the limit, and with a space where a cut can end:
    each cut keeps at most 300 characters, the ellipsis included; a text of 300 or
    fewer is not cut at all; they all cut a longer one to the same text; and each
    takes what any other cut as it is."""
    text = _text(length, space_at)
    cut = {name: how(text) for name, how in CUTS.items()}

    assert len(set(cut.values())) == 1, cut
    once = cut["failure_reason"]
    assert len(once) <= 300
    if length <= 300:
        assert once == text
    else:
        assert once.endswith("…") and once[:-1] == text[:299].rstrip()
    for name, how in CUTS.items():
        assert how(once) == once, f"{name} cut again what was already cut"


# ── the other two cuts of a 300-character text ───────────────────────────────


def test_a_series_that_raised_says_where_its_message_was_cut(tmp_path, caplog):
    """Its row on the tracked-series page, and its line in the log."""
    runner, _ = _runner(tmp_path, [1], {1: RuntimeError("x" * 5000)})

    with caplog.at_level(logging.ERROR, logger="reefarr.runner"), pytest.raises(RuntimeError):
        runner.run()

    said = ("RuntimeError: " + "x" * 5000)[:299] + "…"
    assert runner.status.get(1)["skip_reason"] == f"failed: {said}"
    assert any(f"the series raised {said} —" in record.getMessage() for record in caplog.records)


def test_sonarrs_reasons_for_turning_an_add_down_are_cut_the_same_way():
    response = types.SimpleNamespace(status_code=400, json=lambda: [{"errorMessage": "x" * 5000}])

    said = manage._add_refused(types.SimpleNamespace(response=response))

    assert f"turned the series down: {'x' * 299}…. Check that manage.root_folder" in said


# ── the cut ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text, limit, expected", [
    ("", 3, ""),
    ("abc", 3, "abc"),          # at the limit: as it is
    ("abcd", 3, "ab…"),         # one past: the ellipsis is one of the three
    ("ab cd", 4, "ab…"),        # a space where it ends goes, and the ellipsis is not put after one
    ("a" * 1000, 300, "a" * 299 + "…"),
    ("ab", 1, "…"),             # room for the ellipsis and nothing else
    ("a", 1, "a"),
    # no room at all: nothing, never a slice counted from the end of the text
    # ("abcdef"[:-1] is "abcde", six characters with the ellipsis)
    ("abcdef", 0, ""),
    ("abcdef", -1, ""),
    ("", 0, ""),
])
def test_the_cut(text, limit, expected):
    assert statefile.cut(text, limit) == expected


def test_what_was_cut_once_is_not_cut_again():
    for length in range(0, 40):
        for limit in range(1, 30):
            text = "".join("x " [i % 7 == 3] for i in range(length))
            once = statefile.cut(text, limit)
            assert len(once) <= limit
            assert statefile.cut(once, limit) == once


# ── what reads a reason reads a cut one the same ─────────────────────────────


def _ending_on(phrase: str, end: int) -> str:
    """A refusal whose `phrase` ends on its `end`-th character, words before it
    and yt-dlp's long tail after."""
    lead = end - len(phrase)
    return _refusal(("y" * (lead - 1) + " " if lead else "") + phrase + ". " + SAID)


@pytest.mark.parametrize("end", [40, 150, 299], ids=lambda n: f"ends on character {n}")
def test_a_cut_reason_still_says_what_it_said(tmp_path, end):
    """says_drm and unusable_phrase are all that reads a reason the cache kept, and
    a row says what they find: a cut reason says what the whole one did, however
    far into it the words are, so long as they end before the ellipsis. The 299th
    character is the last a cut keeps."""
    drm = _ending_on("This video is DRM protected", end)
    unusable = _ending_on("Requested format is not available", end)
    cache = ProbeCache(tmp_path / "probe-cache.json")
    cache.record_failure("youtube:a", drm)
    cache.record_failure("youtube:b", unusable)

    assert len(drm) == len(unusable) == 300
    assert says_drm(drm) and says_drm(cache.reason(cache.lookup("youtube:a", 7)))
    assert unusable_phrase(unusable) == "Requested format is not available"
    assert cache.reason(cache.lookup("youtube:b", 7)) == "Requested format is not available"
