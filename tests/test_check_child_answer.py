"""What crosses the pipe between the series form's source check and its child.

The parent's half. A verdict comes back as the form reads it: validate._carried
makes the answer in the child, validate._verdict_from rebuilds it in the web
process. Nothing the child can send gets past the rebuild as anything but a
verdict of the shape the form reads, or no answer at all. The child read
somebody else's page to make what it sends, so every field is held to its
type, every string is cut, the titles to the ones the form shows and the
playback failures to the probes a save can make, and a field that is not what
a verdict holds there refuses the whole answer. The values thrown at it are the
hostile-file matrix's (tests/hostile.py).

The child's half. `reefarr check-one` reads one request from stdin, and
anything that is not one ends with exit 2, a line on stderr and nothing else,
before its stdout is moved or anything is started. It is called in-process
here, where its return value is the exit code, and what it does past the
check (move fd 1, set an alarm, start a memory guard, run the check) is
replaced with stand-ins that record it.
"""

from __future__ import annotations

import io
import json
import os
import signal

import pytest

import hostile
from reefarr import manualgrab, validate
from reefarr.playability import PER_SAVE, Failure, Playability
from reefarr.sources.base import Verdict


def _read(verdict) -> dict:
    """Everything the series form reads off a verdict (series_form.html and
    web._validate_sources), so two verdicts the page cannot tell apart compare
    equal and two it can do not."""
    play = verdict.playability
    return {
        "ok": verdict.ok, "usable": verdict.usable, "summary": verdict.summary,
        "samples": verdict.samples, "counted": verdict.counted, "truncated": verdict.truncated,
        "mentions": verdict.mentions, "show_title": verdict.show_title,
        "show_matches": verdict.show_matches, "unanswered": verdict.unanswered,
        "playability": None if play is None else {
            "state": play.state, "source": play.source, "probed": play.probed,
            "player_client": play.player_client, "played": play.played,
            "failures": [tuple(f) for f in play.failures], "error": play.error,
            "ytdlp_version": play.ytdlp_version, "warns": play.warns,
            "about_videos": play.about_videos, "rate_limited": play.rate_limited,
        },
    }


def _full() -> Verdict:
    """A verdict with every field the form reads set to something."""
    return Verdict(
        ok=True, usable=True, summary="youtube: listed 40 video(s)",
        titles=[f"Junior Vets | S1E{i}" for i in range(1, 21)], counted=40, truncated=True,
        mentions=18, show_title="Junior Vets", show_matches=True,
        playability=Playability(
            state="partly", source="youtube", probed=2, player_client="android",
            played="Junior Vets | S1E2",
            failures=[Failure("Junior Vets | S1E1", "Private video", about_video=True)],
            error="the check fell over", ytdlp_version="2026.08.19"))


def _through(verdict) -> Verdict | None:
    """`verdict` sent the way the child sends it and read the way the web reads it."""
    return validate._verdict_from(json.dumps(validate._carried(verdict)).encode())


# ── the round trip ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("verdict", [
    Verdict(ok=False, usable=False, summary="iview: no show with the slug 'typo'"),
    Verdict(ok=True, usable=False, summary="iview: 'Junior Vets' is a real show, but has no episodes",
            show_title="Junior Vets"),
    Verdict(ok=True, usable=True, summary="iview: 'The Inbestigators' — 2 episode(s) available",
            titles=["The Case of the Copy Cat", "The Case of the Burgled Bags"], counted=2,
            show_title="The Inbestigators", show_matches=False),
    Verdict(ok=True, usable=True, summary="youtube: listed 40 video(s)",
            titles=["Hero Elementary"] * 40, counted=40, truncated=True, mentions=0),
    _full(),
    Verdict(ok=True, usable=True, summary="youtube: listed 2 video(s)", titles=["A", "B"], counted=2,
            mentions=2, playability=Playability(state="drm", source="youtube", probed=2, failures=[
                Failure("A", "This video is DRM protected", drm=True),
                Failure("B", "Sign in to confirm you're not a bot. try again later", rate_limited=True)],
                ytdlp_version=None)),
], ids=["refused", "unusable", "another-show", "no-mention", "every-field", "drm"])
def test_a_verdict_comes_through_the_pipe_as_the_form_reads_it(verdict):
    assert _read(_through(verdict)) == _read(verdict)


def test_only_the_titles_the_form_shows_cross_and_the_counts_made_from_all_of_them_do_too():
    """The child counts mentions over the whole listing; the page shows the
    first few titles (Verdict.samples) and reads no others, so those are all
    that are sent, and the rebuild keeps no more than that whatever arrives."""
    verdict = _full()
    answer = validate._carried(verdict)

    assert answer["titles"] == verdict.samples
    assert answer["counted"] == 40 and answer["mentions"] == 18

    answer["titles"] = ["x"] * 500
    got = validate._verdict_from(json.dumps(answer).encode())
    assert len(got.titles) == validate._SAMPLES == len(verdict.samples)


def test_the_child_cuts_what_it_sends_so_the_pipe_is_small_whatever_the_page_said():
    """A title is the host's to pick, and the web process reads the whole of
    what the child writes before it parses any of it."""
    long = "x" * 100_000
    verdict = Verdict(ok=True, usable=True, summary=long, titles=[long] * 20, counted=20,
                      show_title=long, playability=Playability(
                          state="unplayable", source="youtube", probed=2, played=long,
                          player_client=long, failures=[Failure(long, long)] * 2,
                          error=long, ytdlp_version=long))

    assert len(json.dumps(validate._carried(verdict))) < 30 * validate._MAX_TEXT


def test_what_arrives_is_cut_too():
    answer = validate._carried(_full())
    long = "y" * 100_000
    answer.update(summary=long, titles=[long] * 3, show_title=long)
    answer["playability"].update(played=long, error=long, failures=[
        {"title": long, "reason": long, "drm": False, "about_video": False, "rate_limited": False}] * 9)

    got = validate._verdict_from(json.dumps(answer).encode())

    assert got.summary == long[:validate._MAX_TEXT]
    assert got.titles == [long[:validate._MAX_TEXT]] * 3
    assert got.show_title == long[:validate._MAX_TEXT]
    assert got.playability.played == long[:validate._MAX_TEXT]
    assert len(got.playability.failures) == PER_SAVE, "no more failures than a save can probe"
    assert all(len(f.title) == len(f.reason) == validate._MAX_TEXT for f in got.playability.failures)


# ── anything that is not a verdict ───────────────────────────────────────────


def _assert_a_verdict(verdict, where: str) -> None:
    """Holds what the form does with a verdict: each field the type it is read
    as, no string past the cut, nothing an encode of the page would raise on."""
    hostile.assert_clean(verdict, where, limit=validate._MAX_TEXT)
    assert type(verdict.ok) is bool and type(verdict.usable) is bool, where
    assert type(verdict.truncated) is bool, where
    assert isinstance(verdict.summary, str), where
    assert all(isinstance(t, str) for t in verdict.titles), where
    assert len(verdict.titles) <= validate._SAMPLES, where
    assert type(verdict.counted) is int and verdict.counted >= 0, where
    assert verdict.mentions is None or (type(verdict.mentions) is int and verdict.mentions >= 0), where
    assert verdict.show_title is None or isinstance(verdict.show_title, str), where
    assert verdict.show_matches is None or type(verdict.show_matches) is bool, where
    play = verdict.playability
    if play is None:
        return
    assert isinstance(play.state, str) and isinstance(play.source, str), where
    assert type(play.probed) is int and play.probed >= 0, where
    for name in ("player_client", "played", "error", "ytdlp_version"):
        value = getattr(play, name)
        assert value is None or isinstance(value, str), f"{where}: {name}"
    assert len(play.failures) <= PER_SAVE, where
    for failure in play.failures:
        assert isinstance(failure.title, str) and isinstance(failure.reason, str), where
        assert all(type(flag) is bool for flag in (failure.drm, failure.about_video,
                                                    failure.rate_limited)), where


def test_nothing_a_child_can_send_gets_past_the_parse_but_a_verdict_or_no_answer():
    """One value changed at a time, everywhere in a whole answer: the matrix's
    VALUES at every path, and its SHAPES in place of the whole of it."""
    doc = validate._carried(_full())
    tried = kept = 0
    for path, _ in hostile.paths(doc):
        for label, raw in hostile.VALUES.items():
            got = validate._verdict_from(hostile.with_value(doc, path, raw))
            tried += 1
            if got is not None:
                kept += 1
                _assert_a_verdict(got, f"{'/'.join(map(str, path))} = {label}")
    for label, data in hostile.SHAPES.items():
        assert validate._verdict_from(data) is None, label

    assert tried > 500, "precondition: the matrix walked the answer"
    assert 0 < kept < tried, "precondition: some edits are still verdicts, and most are not"


_NOT_ONE = [
    (("ok",), "1"), (("ok",), '"yes"'), (("ok",), "null"), (("usable",), "0"),
    (("summary",), "null"), (("summary",), "5"), (("summary",), "[]"),
    (("titles",), '"Junior Vets"'), (("titles",), "null"), (("titles", 0), "5"), (("titles", 3), "null"),
    (("counted",), "true"), (("counted",), "-1"), (("counted",), "1.5"), (("counted",), '"40"'),
    (("counted",), "1e999"), (("counted",), "9" * 5000),
    (("truncated",), "1"), (("mentions",), '"18"'), (("mentions",), "-1"), (("mentions",), "false"),
    (("show_title",), "5"), (("show_matches",), "1"),
    (("playability",), '"plays"'), (("playability",), "[]"),
    (("playability", "state"), "null"), (("playability", "source"), "5"),
    (("playability", "probed"), "-1"), (("playability", "probed"), "true"), (("playability", "probed"), "null"),
    (("playability", "player_client"), "[]"), (("playability", "played"), "5"),
    (("playability", "failures"), "{}"), (("playability", "failures"), "null"),
    (("playability", "failures", 0), '"Private video"'),
    (("playability", "failures", 0, "title"), "null"), (("playability", "failures", 0, "reason"), "5"),
    (("playability", "failures", 0, "drm"), "0"), (("playability", "failures", 0, "about_video"), "null"),
    (("playability", "failures", 0, "rate_limited"), '"no"'),
    (("playability", "error"), "{}"), (("playability", "ytdlp_version"), "2026"),
]


@pytest.mark.parametrize("path, raw", _NOT_ONE,
                         ids=["/".join(map(str, path)) + "=" + raw[:12] for path, raw in _NOT_ONE])
def test_a_field_that_is_not_what_a_verdict_holds_there_refuses_the_whole_answer(path, raw):
    """Not a field left out and the rest believed: a verdict is believed whole
    or not at all, and a refused one reads as a check with no answer."""
    assert validate._verdict_from(hostile.with_value(validate._carried(_full()), path, raw)) is None


@pytest.mark.parametrize("path", [("mentions",), ("show_title",), ("show_matches",), ("playability",),
                                  ("playability", "player_client"), ("playability", "played"),
                                  ("playability", "error"), ("playability", "ytdlp_version")])
def test_a_field_that_may_be_empty_may_be_null(path):
    got = validate._verdict_from(hostile.with_value(validate._carried(_full()), path, "null"))

    assert got is not None
    node = got
    for step in path:
        node = getattr(node, step)
    assert node is None


def test_a_child_cannot_make_its_row_read_as_one_whose_check_gave_no_answer():
    """That mark is the web process's own, on a row it made itself, and the form
    words what it says under the rows by it. A child sends a verdict on its
    address or nothing."""
    answer = validate._carried(_full())
    answer["unanswered"] = True

    assert validate._verdict_from(json.dumps(answer).encode()).unanswered is False


def test_a_lone_surrogate_from_a_page_reads_as_a_mark_and_not_as_a_page_that_cannot_be_drawn():
    """json.loads hands back half a surrogate pair as it is, and the first
    UTF-8 encode of the page raises on it: the form would be a 500."""
    got = validate._verdict_from(hostile.with_value(validate._carried(_full()), ("titles", 0), '"\\ud800x"'))

    assert got.titles[0] == "\N{REPLACEMENT CHARACTER}x"


# ── the child's request ──────────────────────────────────────────────────────


VERDICT = Verdict(ok=True, usable=True, summary="youtube: listed 3 video(s)",
                  titles=["Junior Vets | S1E1", "Junior Vets | S1E2", "Hero Elementary"], counted=3,
                  mentions=2)


def _request(**changes) -> dict:
    request = {"type": "youtube", "options": {"url": "https://www.youtube.com/@ZeeKayEducation"},
               "limit": 40, "expect": "Junior Vets", "credentials_file": "/config/.credentials.json",
               "ytdl_defaults": {"player_client": "android"}, "probes": 2, "min_duration": 900,
               "lifetime": 55}
    request.update(changes)
    return request


@pytest.fixture
def past_the_check(monkeypatch):
    """What check_child_main does once it has a request, made safe to run in
    the test process and recorded in the returned dict."""
    seen: dict = {"alarm": None, "guard": None, "checked": None}
    real_dup = os.dup

    def fake_dup(fd):
        raise AssertionError("moved fd 1 for a request that is not one")

    def check(spec_type, options, **kwargs):
        seen["checked"] = (spec_type, options, kwargs)
        return VERDICT

    monkeypatch.setattr(os, "dup", fake_dup)
    monkeypatch.setattr(os, "dup2", lambda *a: None)
    monkeypatch.setattr(manualgrab, "guard_memory", lambda limit: seen.__setitem__("guard", limit))
    monkeypatch.setattr(validate, "check_source", check, raising=False)
    monkeypatch.setattr(signal, "SIGALRM", 14, raising=False)
    monkeypatch.setattr(signal, "alarm", lambda n: seen.__setitem__("alarm", n), raising=False)
    seen["real_dup"] = real_dup
    return seen


def _ask(raw: bytes) -> int:
    return validate.check_child_main(io.BytesIO(raw))


def _one_bad(**changes) -> bytes:
    return json.dumps(_request(**changes)).encode()


def _lifetime(token: str) -> bytes:
    """A whole request whose lifetime is `token`, a number json.dumps never writes."""
    return json.dumps(_request()).replace('"lifetime": 55', f'"lifetime": {token}').encode()


_NOT_A_REQUEST = {
    "empty": b"",
    "not json": b"not json",
    "not UTF-8": b"\xff\xfe\x00",
    "a list": b"[]",
    "null": b"null",
    "a string": b'"youtube"',
    "nested arrays": b"[" * 60000,
    "nested objects": b'{"a":' * 60000,
    "no lifetime": json.dumps({k: v for k, v in _request().items() if k != "lifetime"}).encode(),
    "no options": json.dumps({k: v for k, v in _request().items() if k != "options"}).encode(),
    "type a number": _one_bad(type=5),
    "type null": _one_bad(type=None),
    "options a list": _one_bad(options=["url", "https://www.youtube.com/"]),
    "options a string": _one_bad(options="https://www.youtube.com/"),
    "limit a string": _one_bad(limit="40"),
    "limit a bool": _one_bad(limit=True),
    "limit a float": _one_bad(limit=40.5),
    "limit null": _one_bad(limit=None),
    "expect a number": _one_bad(expect=5),
    "credentials a list": _one_bad(credentials_file=["/config"]),
    "ytdl a string": _one_bad(ytdl_defaults="android"),
    "probes a bool": _one_bad(probes=True),
    "probes a float": _one_bad(probes=1.5),
    "min_duration a string": _one_bad(min_duration="900"),
    "lifetime a word": _one_bad(lifetime="soon"),
    "lifetime a bool": _one_bad(lifetime=True),
    "lifetime null": _one_bad(lifetime=None),
    "lifetime NaN": _lifetime("NaN"),
    "lifetime Infinity": _lifetime("Infinity"),
    "lifetime 1e999": _lifetime("1e999"),
    "lifetime past a float": _lifetime("1" + "0" * 400),
}


@pytest.mark.parametrize("raw", list(_NOT_A_REQUEST.values()), ids=list(_NOT_A_REQUEST))
def test_a_request_that_cannot_be_used_exits_2_quietly(past_the_check, capsys, raw):
    assert _ask(raw) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert "no usable request" in err and "Traceback" not in err
    assert past_the_check["checked"] is None, "a check was made for a request that is not one"
    assert past_the_check["guard"] is None and past_the_check["alarm"] is None


def test_a_good_request_is_checked_with_its_arguments_and_answered_on_the_kept_stdout(
        past_the_check, monkeypatch, tmp_path):
    answer = tmp_path / "answer"
    with open(answer, "wb") as sink:
        monkeypatch.setattr(os, "dup", lambda fd: past_the_check["real_dup"](sink.fileno()))
        code = _ask(json.dumps(_request()).encode())

    assert code == 0
    assert past_the_check["checked"] == (
        "youtube", {"url": "https://www.youtube.com/@ZeeKayEducation"},
        {"limit": 40, "expect": "Junior Vets", "credentials_file": "/config/.credentials.json",
         "ytdl_defaults": {"player_client": "android"}, "probes": 2, "min_duration": 900})
    assert json.loads(answer.read_bytes()) == validate._carried(VERDICT)
    assert past_the_check["alarm"] == 56, "its alarm one second past the lifetime it was given"
    assert past_the_check["guard"] == manualgrab.MAX_CHILD_MEMORY


def test_the_parts_that_may_be_empty_may_be_null(past_the_check, monkeypatch, tmp_path):
    with open(tmp_path / "answer", "wb") as sink:
        monkeypatch.setattr(os, "dup", lambda fd: past_the_check["real_dup"](sink.fileno()))
        code = _ask(json.dumps(_request(expect=None, credentials_file=None, ytdl_defaults=None,
                                        probes=None, min_duration=None)).encode())

    assert code == 0
    assert past_the_check["checked"][2] == {"limit": 40, "expect": None, "credentials_file": None,
                                            "ytdl_defaults": None, "probes": None, "min_duration": None}


def test_a_lifetime_too_long_for_an_alarm_is_the_longest_one(past_the_check, monkeypatch, tmp_path):
    with open(tmp_path / "answer", "wb") as sink:
        monkeypatch.setattr(os, "dup", lambda fd: past_the_check["real_dup"](sink.fileno()))
        code = _ask(json.dumps(_request(lifetime=1e30)).encode())

    assert code == 0
    assert past_the_check["alarm"] == manualgrab._ALARM_MAX
