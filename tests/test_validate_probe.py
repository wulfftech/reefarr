"""Validation probing a source's videos, not just listing them.

ZeeKay is why. It validated as "ok, usable, 18 mentions" while every probe of
every video on it failed: YouTube serves "Made for Kids" videos over SABR, and
only the `android` player client is still handed a real URL. A check that only
proves a listing returns something had no way of knowing.

yt-dlp is replaced here by a double that can *raise* the queued answers as well
as return them (conftest's fake can't), because a failed probe is most of what
is being tested. Nothing here touches a network.
"""

from __future__ import annotations

import html
import re
from types import SimpleNamespace

import pytest
from test_web import _FakeCheck, _FakeSonarr, web_client  # noqa: F401 — web_client is a fixture

import reefarr.playability as playability_mod
from reefarr import credentials, probecache
from reefarr import web as web_module
from reefarr.config import ProviderSpec
from reefarr.playability import (
    PER_SAVE,
    SOCKET_TIMEOUT,
    Failure,
    Playability,
    spot_check,
)
from reefarr.sources import base
from reefarr.sources.base import Candidate, Source, Verdict, failure_reason, probe_or_reason
from reefarr.sources.curiositystream import CuriositystreamSource
from reefarr.sources.iview import IviewSource
from reefarr.validate import check_source
from yt_dlp.utils import DownloadError

ZEEKAY = "https://www.youtube.com/@ZeeKayEducation"


class _Ydl:
    """yt-dlp for these tests: hands out queued answers, and raises the queued
    exceptions. `refuse_format` is a format selector it won't parse, which the
    real one refuses in its constructor, before it has looked at any video."""

    queue: list = []
    calls: list = []
    refuse_format: str | None = None

    def __init__(self, opts):
        if opts.get("format") and opts.get("format") == type(self).refuse_format:
            raise SyntaxError(f"Invalid format specification: Missing closing bracket\n\t{opts['format']}\n\t   ^")
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        type(self).calls.append((url, download, self.opts))
        item = type(self).queue.pop(0) if type(self).queue else {}
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture
def ytdl(monkeypatch):
    """Listing and probing both go through base.YoutubeDL, so this sees both."""
    _Ydl.queue, _Ydl.calls, _Ydl.refuse_format = [], [], None
    monkeypatch.setattr(base, "YoutubeDL", _Ydl)
    return _Ydl


def probes() -> list[tuple]:
    """(url, download, opts) for every probe made — anything but a listing."""
    return [c for c in _Ydl.calls if not c[2].get("extract_flat")]


def listings() -> list[tuple]:
    return [c for c in _Ydl.calls if c[2].get("extract_flat")]


def player_clients(opts):
    return ((opts.get("extractor_args") or {}).get("youtube") or {}).get("player_client")


def entries(*titles, duration=1500):
    """A channel listing, in the channel's own order (newest first)."""
    return {"entries": [
        {"id": f"v{i}", "title": t, "duration": duration, "url": f"https://www.youtube.com/watch?v=v{i}"}
        for i, t in enumerate(titles)
    ]}


def fails(msg, vid="v0"):
    """What yt-dlp raises for one video, dressed the way it dresses it."""
    return DownloadError(f"ERROR: [youtube] {vid}: {msg}")


def plays(**info):
    return {"duration": 1500, "height": 720, **info}


def check_zeekay(queue, expect="Junior Vets", **kw):
    _Ydl.queue = list(queue)
    options = {"url": ZEEKAY, **kw.pop("options", {})}
    kw.setdefault("probes", PER_SAVE)
    return check_source("youtube", options, limit=40, expect=expect, **kw)


def junior_vets(n=5):
    return entries(*[f"Junior Vets | S1E{i}" for i in range(1, n + 1)])


# ── the four outcomes ──────────────────────────────────────────────────────


def test_a_video_that_plays_is_one_probe_and_fine(ytdl):
    v = check_zeekay([junior_vets(), plays()])

    assert v.playability.state == "plays"
    assert v.playability.played == "Junior Vets | S1E1"
    assert v.playability.probed == 1
    assert len(probes()) == 1, "stops at the first video that plays"
    assert not v.playability.warns


def test_every_probed_video_failing_warns_with_yt_dlps_reason(ytdl):
    """ZeeKay under the default client."""
    msg = "Requested format is not available. Use --list-formats for a list of available formats"
    v = check_zeekay([junior_vets(), fails(msg, "v0"), fails(msg, "v1")])

    play = v.playability
    assert play.state == "unplayable"
    assert play.warns
    assert play.probed == 2
    # yt-dlp's reason, less the "Use --list-formats" nobody at a form can run
    assert [f.reason for f in play.failures] == ["Requested format is not available."] * 2
    assert not play.about_videos, "a format nobody can have is not one video's problem"
    assert play.player_client is None, "yt-dlp chose the client"


def test_a_bad_video_then_a_good_one_plays_and_names_the_bad_one(ytdl):
    """One private video is not a broken source."""
    v = check_zeekay([junior_vets(), fails("Private video. Sign in if you've been granted access to this video"),
                      plays()])

    play = v.playability
    assert play.state == "partly"
    assert not play.warns
    assert play.probed == 2
    assert play.played == "Junior Vets | S1E2"
    assert play.failures[0].title == "Junior Vets | S1E1"
    assert play.failures[0].reason.startswith("Private video")


def test_a_drm_error_is_drm_not_unplayable(ytdl):
    """A fully DRM'd video doesn't come back with has_drm: yt-dlp filters the
    formats out and raises (YoutubeDL.raise_no_formats)."""
    v = check_zeekay([junior_vets(), fails("This video is DRM protected"), fails("This video is DRM protected")])

    assert v.playability.state == "drm"
    assert v.playability.warns


def test_a_probe_that_reports_drm_is_refused_not_played(ytdl):
    """The other path: a probe that succeeds with has_drm set, which is exactly
    what matcher.confirm refuses."""
    v = check_zeekay([junior_vets(), plays(has_drm=True), plays(has_drm=True)])

    assert v.playability.state == "drm"
    assert v.playability.played is None


def test_a_drm_video_then_a_playable_one_plays(ytdl):
    v = check_zeekay([junior_vets(), plays(has_drm=True), plays()])

    assert v.playability.state == "partly"
    assert v.playability.failures[0].drm


def test_reasons_about_the_videos_themselves_are_told_apart(ytdl):
    """Private and age-gated videos say nothing about a player client, so the
    form mustn't offer one as the fix."""
    v = check_zeekay([junior_vets(), fails("Private video. Sign in if you've been granted access to this video"),
                      fails("Sign in to confirm your age. This video may be inappropriate for some users.")])

    assert v.playability.state == "unplayable"
    assert v.playability.about_videos
    assert not v.playability.rate_limited


def test_one_private_video_does_not_hide_a_settings_problem(ytdl):
    """ZeeKay under the default client, when its newest video is also private.
    The format failure is the one that matters, so the form still has to name
    the player client."""
    v = check_zeekay([junior_vets(), fails("Private video. Sign in if you've been granted access to this video"),
                      fails("Requested format is not available.", "v1")])

    assert v.playability.state == "unplayable"
    assert not v.playability.about_videos


def test_one_drm_failure_among_others_is_drm(ytdl):
    """The runner refuses the DRM'd one, whatever the other failed on."""
    v = check_zeekay([junior_vets(), fails("Unable to download JSON metadata"),
                      fails("This video is DRM protected", "v1")])

    assert v.playability.state == "drm"


def test_yt_dlp_returning_nothing_is_that_videos_failure(ytdl):
    """extract_info can hand back None without raising. That video didn't play;
    it's not the check falling over."""
    v = check_zeekay([junior_vets(), None, None])

    play = v.playability
    assert play.state == "unplayable"
    assert play.warns
    assert [f.reason for f in play.failures] == ["yt-dlp returned nothing for it"] * 2


# yt-dlp's exact wording (extractor/youtube/_video.py), for a session YouTube
# has throttled. It starts "Video unavailable", which on its own is about a video.
_RATE_LIMITED = (
    "Video unavailable. This content isn't available, try again later. The current session has been "
    "rate-limited by YouTube for up to an hour. It is recommended to use `-t sleep` to add a delay between "
    "video requests to avoid exceeding the rate limit. For more information, refer to  "
    "https://github.com/yt-dlp/yt-dlp/wiki/Extractors#this-content-isnt-available-try-again-later"
)


def test_a_rate_limit_is_about_this_server_not_the_videos(ytdl):
    """Both probes hit it, and the fetch loop shares the server. Telling
    somebody the videos are the problem and to save anyway is wrong."""
    v = check_zeekay([junior_vets(), fails(_RATE_LIMITED), fails(_RATE_LIMITED, "v1")])

    play = v.playability
    assert play.warns
    assert not play.about_videos
    assert play.rate_limited
    # and minus the advice for a command line nobody at a form is using
    assert play.failures[0].reason == (
        "Video unavailable. This content isn't available, try again later. The current session has been "
        "rate-limited by YouTube for up to an hour.")



def test_an_http_429_is_a_rate_limit_too(ytdl):
    """Most sites say it as a status, not in YouTube's words: CuriosityStream's
    probes all came back "HTTP Error 429: Too Many Requests" on 2026-10-10, and
    the form said the videos were the problem."""
    too_many = ("Unable to download JSON metadata: HTTP Error 429: Too Many Requests "
                "(caused by <HTTPError 429: Too Many Requests>)")
    v = check_zeekay([junior_vets(), fails(too_many), fails(too_many, "v1")])

    assert v.playability.rate_limited
    assert not v.playability.about_videos

def test_a_rate_limit_on_one_probe_does_not_hide_a_settings_problem_on_the_other(ytdl):
    """ZeeKay under the default client, with the limit starting between its
    two probes. The format failure is still evidence against the settings, so
    this isn't the "says nothing about the source" case, any more than one
    private video beside it is (test_one_private_video_does_not_hide_a_settings_problem)."""
    v = check_zeekay([junior_vets(), fails("Requested format is not available."), fails(_RATE_LIMITED, "v1")])

    play = v.playability
    assert play.state == "unplayable"
    assert not play.rate_limited
    assert not play.about_videos


def test_a_rate_limit_beside_a_private_video_is_still_a_rate_limit(ytdl):
    """Neither failure says anything against the settings, so waiting is still
    the advice, not a player client for a private video."""
    v = check_zeekay([junior_vets(), fails("Private video. Sign in if you've been granted access to this video"),
                      fails(_RATE_LIMITED, "v1")])

    play = v.playability
    assert play.state == "unplayable"
    assert play.rate_limited


@pytest.mark.parametrize("state, warns", [
    ("plays", False),
    ("partly", False),
    ("unplayable", True),
    ("drm", True),
    ("no-login", True),
    ("inconclusive", False),
    ("unchecked", False),
    ("skipped", False),
])
def test_warns_only_on_states_that_should_stop_a_save(state, warns):
    assert Playability(state=state, source="youtube").warns is warns


# ── no usable listing, no probe ────────────────────────────────────────────


class _ListsThenJudges(Source):
    """Lists real candidates, then returns whatever verdict it was told to —
    so the only thing between these and a probe is check_source's own guard."""

    name = "fake"

    def __init__(self, ok=True, usable=True, **_kw):
        self.ok, self.usable = ok, usable

    def enumerate(self, limit):
        return [Candidate(source=self.name, id=f"f{i}", url=f"https://example.invalid/f{i}", title=f"t{i}")
                for i in range(3)]

    def validate(self, limit):
        listed = self.enumerate(limit)
        return Verdict(ok=self.ok, usable=self.usable, summary="fake", titles=[c.title for c in listed],
                       counted=len(listed))


@pytest.mark.parametrize("ok, usable", [(True, False), (False, False)])
def test_a_listing_that_is_not_usable_is_never_probed(ytdl, monkeypatch, ok, usable):
    import reefarr.validate as validate_mod
    monkeypatch.setitem(validate_mod.REGISTRY, "fake", _ListsThenJudges)

    v = check_source("fake", {"ok": ok, "usable": usable}, probes=PER_SAVE)

    assert _Ydl.calls == []
    assert v.playability is None


def test_the_same_fake_listing_is_probed_once_it_is_usable(ytdl, monkeypatch):
    """The control for the test above: without it, that one would pass on a
    fake that never reached the probe at all."""
    import reefarr.validate as validate_mod
    monkeypatch.setitem(validate_mod.REGISTRY, "fake", _ListsThenJudges)
    _Ydl.queue = [plays()]

    v = check_source("fake", {}, probes=PER_SAVE)

    assert v.playability.state == "plays"
    assert len(probes()) == 1


def test_a_listing_that_failed_is_never_probed(ytdl):
    v = check_zeekay([{"entries": []}])

    assert v.ok is False
    assert probes() == []
    assert v.playability is None


def test_nothing_listed_means_nothing_probed(ytdl):
    src = IviewSource(show="thing")
    assert spot_check(src, []) is None
    assert _Ydl.calls == []


# ── a row that already warns isn't probed ──────────────────────────────────


def test_a_channel_that_never_names_the_series_is_not_probed(ytdl):
    """The row already warns about it, and another show's video playing says
    nothing about this one."""
    listing = entries("Adiboo Mission Earth S1 EP46", "Hero Elementary", "Junior Vets but spelled wrong")
    v = check_zeekay([listing, plays()], expect="Walking With Dinosaurs")

    assert v.mentions == 0
    assert probes() == []
    assert v.playability is None


def test_an_address_that_is_some_other_show_is_not_probed(ytdl, monkeypatch):
    routes = _iview_routes(_iview_row("WD2501H001S00", "The Orphan", "2026-09-01 20:00:00"),
                           title="Gardening Australia")
    monkeypatch.setattr(IviewSource, "_get", lambda self, path: routes.get(path))
    _Ydl.queue = [plays()]

    v = check_source("iview", {"show": "thing"}, expect="Walking With Dinosaurs", probes=PER_SAVE)

    assert v.show_matches is False
    assert _Ydl.calls == []
    assert v.playability is None


# ── CuriosityStream: public listing, paid probe ────────────────────────────


def _cs_payload(*titles):
    return {"id": 2, "title": "Curious Minds: The Internet",
            "media": [{"id": 1000 + i, "title": t, "duration": 1500, "collection_order": i}
                      for i, t in enumerate(titles)]}


@pytest.fixture
def no_ambient_login(monkeypatch):
    for var in credentials.ENV_VARS["curiositystream"]:
        monkeypatch.delenv(var, raising=False)


def test_curiositystream_without_a_login_says_no_login_and_probes_nothing(ytdl, monkeypatch, tmp_path,
                                                                            no_ambient_login):
    monkeypatch.setattr(CuriositystreamSource, "_get", lambda self: _cs_payload("One", "Two"))

    v = check_source("curiositystream", {"series": "2"}, credentials_file=tmp_path / "none.json",
                     probes=PER_SAVE)

    assert "no CuriosityStream login is set" in v.summary
    assert v.playability is None, "the source row already says it; a probe would say something false"
    assert _Ydl.calls == []


def test_a_source_needing_a_login_is_never_probed_without_one(ytdl):
    """Defence in depth, in case CuriosityStream's validate() ever calls a
    login-less listing usable. yt-dlp's CS extractor keeps its token on the
    class, so a long-lived web process could otherwise ride on an old one."""
    src = CuriositystreamSource(series="2")
    listed = [Candidate(source="curiositystream", id="1000", url="https://curiositystream.com/video/1000",
                        title="One")]

    play = spot_check(src, listed)

    assert play.state == "no-login"
    assert play.warns
    assert _Ydl.calls == []


def test_curiositystream_with_a_login_probes_under_it(ytdl, monkeypatch, tmp_path, no_ambient_login):
    store = tmp_path / "credentials.json"
    credentials.save(store, "curiositystream", "viewer@example.com", "hunter2")
    monkeypatch.setattr(CuriositystreamSource, "_get", lambda self: _cs_payload("One", "Two"))
    _Ydl.queue = [DownloadError("ERROR: [curiositystream] 1000: curiositystream said: Invalid credentials"),
                  DownloadError("ERROR: [curiositystream] 1001: curiositystream said: Invalid credentials")]

    v = check_source("curiositystream", {"series": "2", "season": 1}, credentials_file=store,
                     probes=PER_SAVE)

    assert probes()[0][2]["username"] == "viewer@example.com"
    assert v.playability.state == "unplayable"
    assert v.playability.failures[0].reason == "curiositystream said: Invalid credentials"


def test_a_password_yt_dlp_repeats_is_never_shown_or_logged(ytdl, monkeypatch, tmp_path, no_ambient_login,
                                                            caplog):
    store = tmp_path / "credentials.json"
    credentials.save(store, "curiositystream", "viewer@example.com", "hunter2")
    monkeypatch.setattr(CuriositystreamSource, "_get", lambda self: _cs_payload("One"))
    _Ydl.queue = [DownloadError("ERROR: login refused for viewer@example.com / hunter2")]

    with caplog.at_level("DEBUG"):
        v = check_source("curiositystream", {"series": "2", "season": 1}, credentials_file=store,
                         probes=PER_SAVE)

    reason = v.playability.failures[0].reason
    assert "hunter2" not in reason
    assert "stored login" in reason, "says why there's no reason to show"
    assert "could not probe" in caplog.text, "the probe's own log line was reached"
    assert "hunter2" not in caplog.text


def _logged_in_cs(password):
    src = CuriositystreamSource(series="2")
    src.ytdl_opts = {"username": "viewer@example.com", "password": password}
    return src


_CS_ONE = Candidate(source="curiositystream", id="1000", url="https://curiositystream.com/video/1000",
                    title="One", duration=1500)


def _yt_dlp_raises(msg, vid, ie="curiositystream"):
    """What yt-dlp raises for an extractor's own error, built the way it builds
    it: an ExtractorError dressed "[ie] id: msg", then a DownloadError raised
    while handling it, carrying it as exc_info too."""
    inner = _ExtractorError(msg, f"[{ie}] {vid}: {msg}")
    outer = DownloadError("ERROR: " + str(inner))
    outer.exc_info = (type(inner), inner, None)
    return _raised_while_handling(inner, outer)


def test_a_password_that_is_one_of_yt_dlps_own_words_is_not_pointed_at(ytdl, monkeypatch, tmp_path,
                                                                        no_ambient_login, caplog):
    """Swapping the password for a marker where it occurs spells it out when
    it's a word yt-dlp uses anyway: "[<hidden>stream] 1000: <hidden>stream
    said..." tells anybody who knows how yt-dlp tags a CuriosityStream error
    that the password is "curiosity"."""
    store = tmp_path / "credentials.json"
    credentials.save(store, "curiositystream", "viewer@example.com", "curiosity")
    monkeypatch.setattr(CuriositystreamSource, "_get", lambda self: _cs_payload("One", "Two"))
    _Ydl.queue = [_yt_dlp_raises("curiositystream said: Subscription required", "1000"),
                  _yt_dlp_raises("curiositystream said: Subscription required", "1001")]

    with caplog.at_level("DEBUG"):
        v = check_source("curiositystream", {"series": "2", "season": 1}, credentials_file=store,
                         probes=PER_SAVE)

    assert "could not probe" in caplog.text
    for shown in [caplog.text, *(f.reason for f in v.playability.failures)]:
        assert "<hidden>" not in shown
        assert "stream said" not in shown
        assert "stream]" not in shown


def test_the_runners_probe_log_does_not_point_at_it_either(ytdl, caplog):
    """probe_or_reason's log line is the runner's too, validate_playability or not."""
    _Ydl.queue = [_yt_dlp_raises("curiositystream said: Subscription required", "1000")]

    with caplog.at_level("DEBUG"):
        assert probe_or_reason(_CS_ONE.url, {"username": "viewer@example.com", "password": "curiosity"})[0] is None

    assert "could not probe" in caplog.text
    assert "<hidden>" not in caplog.text
    assert "stream said" not in caplog.text


@pytest.mark.parametrize("password, said, part", [
    # a run of spaces, which the collapse to one line closes up
    ("correct  horse", "ERROR: login refused: correct  horse", "horse"),
    # straddling the 300-character cut, which would leave the front of it
    ("S3cretPassw0rdLong", "ERROR: " + "x" * 290 + " S3cretPassw0rdLong and more", "S3cretPas"),
])
def test_an_echoed_password_is_caught_before_the_reason_is_tidied(ytdl, password, said, part):
    _Ydl.queue = [DownloadError(said)]

    play = spot_check(_logged_in_cs(password), [_CS_ONE])

    assert part not in play.failures[0].reason


def test_a_password_in_an_error_yt_dlp_did_not_wrap_is_not_shown_or_logged(ytdl, caplog):
    """A raw extractor bug arrives as itself, not as a DownloadError, and goes
    down the per-probe path, which has a log line of its own."""
    _Ydl.queue = [RuntimeError("token for hunter2 rejected")]

    with caplog.at_level("DEBUG"):
        play = spot_check(_logged_in_cs("hunter2"), [_CS_ONE])

    assert "hunter2" not in play.failures[0].reason
    assert "could not probe" in caplog.text
    assert "hunter2" not in caplog.text


def test_a_password_in_an_error_outside_the_probes_is_not_shown_or_logged(ytdl, monkeypatch, caplog, web_client):
    def boom(*a, **k):
        raise RuntimeError("token for hunter2 rejected")

    monkeypatch.setattr(playability_mod, "choose", boom)
    with caplog.at_level("DEBUG"):
        play = spot_check(_logged_in_cs("hunter2"), [_CS_ONE])

    assert play.state == "unchecked"
    assert "hunter2" not in play.error
    assert "checking whether" in caplog.text
    assert "hunter2" not in caplog.text

    client, _, _ = web_client
    _series()
    hue, mark, text = _beside_a_warning(client, play)
    assert (hue, mark) == ("none", "minus"), "drawn as a check that fell over"
    assert "hunter2" not in text


def test_a_short_listing_falls_back_to_the_runners_default_floor(ytdl, monkeypatch, tmp_path, no_ambient_login):
    """Under five durations the listing implies no floor (runner._derive_floor),
    and the runner falls back to its 600s default. So does this, or a
    collection with a free trailer first would probe the trailer, watch it
    play, and say so about episodes that are DRM'd."""
    store = tmp_path / "credentials.json"
    credentials.save(store, "curiositystream", "viewer@example.com", "hunter2")
    payload = {"id": 2, "title": "Curious Minds: The Internet", "media": [
        {"id": 1000, "title": "Trailer", "duration": 120, "collection_order": 0},
        *[{"id": 1000 + i, "title": f"Episode {i}", "duration": 1500, "collection_order": i} for i in (1, 2, 3)],
    ]}
    monkeypatch.setattr(CuriositystreamSource, "_get", lambda self: payload)
    _Ydl.queue = [DownloadError("ERROR: [curiositystream] 1001: This video is DRM protected"),
                  DownloadError("ERROR: [curiositystream] 1002: This video is DRM protected")]

    v = check_source("curiositystream", {"series": "2"}, credentials_file=store, probes=PER_SAVE)

    assert [c[0] for c in probes()] == ["https://curiositystream.com/video/1001",
                                        "https://curiositystream.com/video/1002"]
    assert v.playability.state == "drm"


# ── which videos get probed ────────────────────────────────────────────────


def test_a_channel_probes_the_videos_that_name_the_series(ytdl):
    """A second video from another show playing fine says nothing about this one."""
    listing = entries("Adiboo Mission Earth S1 EP46", "Junior Vets | S1E1 | ZeeKay Education",
                      "Hero Elementary", "Junior Vets | S1E2", "Junior Vets | S1E3")
    check_zeekay([listing, fails("nope"), fails("nope")])

    assert [c[0] for c in probes()] == ["https://www.youtube.com/watch?v=v1",
                                        "https://www.youtube.com/watch?v=v3"]


def test_one_naming_video_is_probed_alone(ytdl):
    """Not topped up from other shows: one of those playing would read as
    'plays' about a show it isn't."""
    listing = entries("Adiboo Mission Earth S1 EP46", "Junior Vets | S1E1", "Hero Elementary")
    v = check_zeekay([listing, fails("nope")])

    assert [c[0] for c in probes()] == ["https://www.youtube.com/watch?v=v1"]
    assert v.playability.probed == 1
    assert v.playability.state == "unplayable"


def test_no_series_title_means_the_top_of_the_listing(ytdl):
    """With nothing to name, the listing's own order: newest first on a channel.
    (A channel that names nothing *with* a title known isn't probed at all.)"""
    listing = entries("Adiboo Mission Earth S1 EP46", "Hero Elementary", "Junior Vets but spelled wrong")
    check_zeekay([listing, fails("nope"), fails("nope")], expect=None)

    assert [c[0] for c in probes()] == ["https://www.youtube.com/watch?v=v0",
                                        "https://www.youtube.com/watch?v=v1"]


def test_choose_takes_titles_naming_the_series_unless_the_address_is_one_show():
    """choose() on its own, where the naming titles are only some of the
    listing: the same names_series _mentions counts with, in listing order."""
    listed = [Candidate(source="youtube", id=f"v{i}", url=f"https://www.youtube.com/watch?v=v{i}", title=t,
                        duration=1500)
              for i, t in enumerate(["Hero Elementary", "Junior Vets | S1E1", "Adiboo", "Junior Vets | S1E2"])]

    assert [c.id for c in playability_mod.choose(listed, scoped=False, expect="Junior Vets")] == ["v1", "v3"]
    assert [c.id for c in playability_mod.choose(listed, scoped=True, expect="Junior Vets")] == ["v0", "v1"]


def _iview_routes(*rows, title="Walking With Dinosaurs"):
    return {
        "/show/thing": {"title": title, "_embedded": {"seriesList": [
            {"_links": {"self": {"href": "/series/thing/1"}}}]}},
        "/series/thing/1": {"_embedded": {"videoEpisodes": list(rows)}},
    }


def _iview_row(house, subtitle, pub, duration=1500):
    return {"houseNumber": house, "displaySubtitle": subtitle, "pubDate": pub, "duration": duration,
            "shareUrl": f"https://iview.abc.net.au/video/{house}"}


def test_an_address_that_is_one_show_ignores_the_series_name(ytdl, monkeypatch):
    """An iview slug is a show: its titles are episode titles and have no reason
    to repeat the series name, so the newest episode is the one to try."""
    routes = _iview_routes(
        _iview_row("WD2501H002S00", "Walking With Dinosaurs: The Making Of", "2026-08-01 20:00:00"),
        _iview_row("WD2501H001S00", "The Orphan", "2026-09-01 20:00:00"),
    )
    monkeypatch.setattr(IviewSource, "_get", lambda self, path: routes.get(path))
    _Ydl.queue = [plays()]

    v = check_source("iview", {"show": "thing"}, expect="Walking With Dinosaurs", probes=PER_SAVE)

    assert v.playability.played == "The Orphan"
    assert probes()[0][0] == "https://iview.abc.net.au/video/WD2501H001S00"


def test_a_clip_under_the_listings_floor_is_passed_over(ytdl):
    """A free trailer playing fine says nothing about the episodes behind it."""
    listing = {"entries": [
        {"id": "v0", "title": "Junior Vets | trailer", "duration": 45},
        *[{"id": f"v{i}", "title": f"Junior Vets | S1E{i}", "duration": 1500} for i in range(1, 6)],
    ]}
    check_zeekay([listing, plays()])

    assert probes()[0][0] == "https://www.youtube.com/watch?v=v1"


def test_the_series_min_duration_beats_the_derived_floor(ytdl):
    """runner._duration_floor's order: a number somebody typed wins."""
    listing = {"entries": [
        {"id": "v0", "title": "Junior Vets | short", "duration": 45},
        *[{"id": f"v{i}", "title": f"Junior Vets | S1E{i}", "duration": 1500} for i in range(1, 6)],
    ]}
    check_zeekay([listing, plays()], min_duration=30)

    assert probes()[0][0] == "https://www.youtube.com/watch?v=v0"


def test_a_premiere_that_has_not_aired_is_passed_over(ytdl):
    """A channel's /videos tab lists its scheduled premieres first, with no
    duration, and nobody can play one yet. yt-dlp's flat entry says so in
    live_status."""
    listing = junior_vets(4)
    for entry in listing["entries"][:2]:
        entry.update(live_status="is_upcoming", duration=None)

    v = check_zeekay([listing, plays()])

    assert probes()[0][0] == "https://www.youtube.com/watch?v=v2"
    assert v.playability.played == "Junior Vets | S1E3"


def test_a_listing_of_nothing_but_premieres_still_probes_them(ytdl):
    """The way a listing of nothing but clips still probes a clip: passed over
    only while anything else is listed."""
    listing = junior_vets(2)
    for entry in listing["entries"]:
        entry.update(live_status="is_upcoming", duration=None)

    check_zeekay([listing, fails("Premieres in 2 days"), fails("Premieres in 3 days", "v1")])

    assert len(probes()) == 2


def _clips(*durations, titles=None):
    return [Candidate(source="youtube", id=f"v{i}", url=f"https://www.youtube.com/watch?v=v{i}",
                      title=(titles[i] if titles else f"Junior Vets | {i}"), duration=d)
            for i, d in enumerate(durations)]


def test_a_min_duration_of_zero_takes_any_length():
    """The form allows 0, and the runner then accepts anything. 0 is a number
    somebody typed, not a blank to fall through."""
    listed = _clips(45, 1500, 1500, 1500, 1500, 1500)
    assert [c.id for c in playability_mod.choose(listed, scoped=True, min_duration=0)] == ["v0", "v1"]


def test_a_video_whose_length_is_unknown_is_not_a_clip():
    """The runner only rejects a duration it knows (Runner._fulfil)."""
    listed = _clips(None, 45, 1500)
    assert [c.id for c in playability_mod.choose(listed, scoped=True)] == ["v0", "v2"]


def test_a_video_exactly_at_the_floor_is_kept():
    listed = _clips(599, 600, 1500)
    assert [c.id for c in playability_mod.choose(listed, scoped=True, min_duration=600)] == ["v1", "v2"]


def test_a_listing_of_nothing_but_clips_still_probes_them():
    """A show of five-minute episodes, no min_duration, too few to derive a
    floor: the 600s default rejects the lot, so there's nothing longer to
    prefer. Probing nothing would leave the source with no playback line."""
    listed = _clips(300, 300, 300, 300)
    assert [c.id for c in playability_mod.choose(listed, scoped=True)] == ["v0", "v1"]


def test_the_floor_comes_from_the_whole_listing_not_the_videos_naming_the_series():
    """runner._plan derives it from everything a source lists. Here that's a
    channel of short videos, whose floor lets a five-minute Junior Vets through;
    derived from the two naming videos alone there'd be too few durations, the
    600s default would apply, and the five-minute one would be passed over."""
    titles = ["Short A", "Junior Vets | mini", "Short B", "Short C", "Junior Vets | S1E1", "Short D"]
    listed = _clips(200, 300, 200, 200, 1500, 200, titles=titles)

    assert [c.id for c in playability_mod.choose(listed, scoped=False, expect="Junior Vets")] == ["v1", "v4"]


def test_a_one_video_listing_is_probed_once(ytdl):
    v = check_zeekay([entries("Junior Vets | S1E1"), fails("nope")])

    assert v.playability.state == "unplayable"
    assert v.playability.probed == 1
    assert len(probes()) == 1


def test_never_more_than_two_probes(ytdl):
    """Two a source, even if a caller offers it more of a budget than that."""
    check_zeekay([junior_vets(5)] + [fails("nope")] * 5, probes=5)
    assert len(probes()) == 2


def test_a_budget_of_one_is_one_probe(ytdl):
    """What's left of a save's two after an earlier source used one."""
    v = check_zeekay([junior_vets(), fails("nope"), plays()], probes=1)

    assert len(probes()) == 1
    assert v.playability.state == "unplayable"
    assert v.playability.probed == 1


def test_a_spent_budget_probes_nothing_and_says_so(ytdl):
    v = check_zeekay([junior_vets()], probes=0)

    assert probes() == []
    assert v.playability.state == "skipped"
    assert not v.playability.warns


def _save_checks(*listings, playability=True):
    """web._validate_sources over one YouTube source per listing, with the real
    check_source underneath: the budget is the loop's, so only the loop shows it.
    Made in this process, where the fake yt-dlp is; the web makes each one in a
    child of its own (validate.check_within, tests/test_source_check_child.py)."""
    cfg = SimpleNamespace(validate_playability=playability, catalogue_limit=40, credentials_file=None,
                          provider=lambda name: ProviderSpec())
    entry = {"sources": [{"type": "youtube", "url": f"https://www.youtube.com/@channel{i}"}
                         for i in range(len(listings))]}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(web_module, "check_source",
                      lambda *args, deadline=None, **kwargs: check_source(*args, **kwargs))
        return web_module._validate_sources(entry, cfg, "Junior Vets")


def test_a_save_makes_two_probes_however_many_sources_it_has(ytdl):
    """The first source uses both; the two after it are told so, not probed."""
    _Ydl.queue = [junior_vets(), fails("nope"), fails("nope"), junior_vets(), junior_vets()]

    verdicts, blocking, warning = _save_checks(1, 2, 3)

    assert len(probes()) == 2
    assert [c[0] for c in probes()] == ["https://www.youtube.com/watch?v=v0", "https://www.youtube.com/watch?v=v1"]
    assert [v.playability.state for v in verdicts] == ["unplayable", "skipped", "skipped"]
    assert warning and not blocking
    # in the form's order, the order the runner checks them: the first source
    # listed first, and so it's the one that got the probes
    assert [c[0] for c in listings()] == [f"https://www.youtube.com/@channel{i}/videos" for i in range(3)]


def test_one_private_video_is_not_a_warning_when_the_probes_ran_out_before_a_second(ytdl):
    """Source 1 plays on its first probe and leaves one. With both, a private
    video followed by one that plays is "partly", which doesn't warn, so where
    a source sits in the list mustn't be what decides that it does."""
    _Ydl.queue = [junior_vets(), plays(),
                  junior_vets(), fails("Private video. Sign in if you've been granted access to this video")]

    verdicts, _, warning = _save_checks(1, 2)

    assert [(v.playability.state, v.playability.probed) for v in verdicts] == [("plays", 1), ("inconclusive", 1)]
    assert not warning


def test_a_one_video_listing_whose_video_is_private_still_warns(ytdl):
    """Nothing was cut short there: that one video is all the runner has."""
    v = check_zeekay([entries("Junior Vets | S1E1"), fails("Private video. Sign in if you've been granted access")])

    assert v.playability.state == "unplayable"
    assert v.playability.warns


def test_a_probe_whose_answer_cannot_be_read_is_that_videos_failure(ytdl):
    """apply_probe reading a release date that isn't one. It counts against
    that video and its probe is counted, so the save's two-probe bound holds
    and the sources after it are told there were none left."""
    _Ydl.queue = [junior_vets(), fails("nope"), plays(release_date="20261399"), junior_vets(), junior_vets()]

    verdicts, _, _ = _save_checks(1, 2, 3)

    assert len(probes()) == 2
    assert [(v.playability.state, v.playability.probed) for v in verdicts] == [
        ("unplayable", 2), ("skipped", 0), ("skipped", 0)]


def test_a_probe_that_raises_is_counted_all_the_same(ytdl):
    """The test above fails after probe_or_reason has answered. This one fails
    inside it: an extractor bug yt-dlp re-raises raw. That probe was still
    made, so it's counted before it's made, not once it answers, or source 1
    reports none and source 2 is handed a fresh two."""
    _Ydl.queue = [junior_vets(), RuntimeError("boom"), RuntimeError("boom"), junior_vets(), junior_vets()]

    verdicts, _, _ = _save_checks(1, 2, 3)

    assert len(probes()) == 2
    assert [(v.playability.state, v.playability.probed) for v in verdicts] == [
        ("unplayable", 2), ("skipped", 0), ("skipped", 0)]


def test_a_check_that_falls_over_after_a_probe_still_counts_it(ytdl, monkeypatch):
    """Whatever raises outside a probe's own try, the probes already made were
    made, and the budget is only as good as that count."""
    class Broken:
        def search(self, text):
            raise RuntimeError("boom")

    monkeypatch.setattr(playability_mod, "_ABOUT_THE_VIDEO", Broken())

    v = check_zeekay([junior_vets(), fails("nope")])

    assert v.playability.state == "unchecked"
    assert v.playability.probed == 1


def test_a_source_that_already_warns_leaves_the_probes_for_the_next(ytdl):
    """Source 1 never names the series: its row warns, and a probe of another
    show's video would have spent what source 2 needed."""
    _Ydl.queue = [entries("Hero Elementary", "Adiboo"), junior_vets(), fails("nope"), plays()]

    verdicts, _, _ = _save_checks(1, 2)

    assert verdicts[0].mentions == 0 and verdicts[0].playability is None
    assert verdicts[1].playability.state == "partly"
    assert verdicts[1].playability.probed == 2


def test_a_save_with_validate_playability_off_probes_nothing(ytdl):
    _Ydl.queue = [junior_vets(), junior_vets()]

    verdicts, _, warning = _save_checks(1, 2, playability=False)

    assert probes() == []
    assert [v.playability for v in verdicts] == [None, None]
    assert not warning


# ── probed exactly the way the runner probes ───────────────────────────────


def test_the_sources_player_client_reaches_the_validation_probe(ytdl):
    """The ZeeKay case itself."""
    v = check_zeekay([junior_vets(), fails("nope"), fails("nope")], options={"yt_dlp": {"player_client": "android"}})

    assert player_clients(probes()[0][2]) == ["android"]
    assert v.playability.player_client == "android", "so the form doesn't say to switch to it"


def test_the_providers_block_reaches_it_and_the_sources_own_wins(ytdl):
    check_zeekay([junior_vets(), plays()], ytdl_defaults={"player_client": "ios"})
    assert player_clients(probes()[-1][2]) == ["ios"]

    check_zeekay([junior_vets(), plays()], ytdl_defaults={"player_client": "ios"},
                 options={"yt_dlp": {"player_client": "android"}})
    assert player_clients(probes()[-1][2]) == ["android"]


def test_a_validation_probe_is_bounded_by_a_socket_timeout(ytdl):
    check_zeekay([junior_vets(), plays()])

    assert SOCKET_TIMEOUT == 10, "the figure README and config.example.yml work the worst case out from"
    assert probes()[0][2]["socket_timeout"] == SOCKET_TIMEOUT
    assert "socket_timeout" not in listings()[0][2], "only the probe; the listing is unchanged"


def test_a_validation_probe_gives_up_instead_of_retrying(ytdl):
    """yt-dlp tries a YouTube watch page and each player client's API call four
    times over, so a stalled connection is a dozen timeouts a probe. Somebody
    is waiting on this one: a failed read is that probe's answer."""
    check_zeekay([junior_vets(), plays()])

    opts = probes()[0][2]
    assert (opts["extractor_retries"], opts["retries"], opts["fragment_retries"]) == (0, 0, 0)
    assert "extractor_retries" not in listings()[0][2]


def test_the_runners_probe_is_unchanged(ytdl):
    """Nobody is waiting on the runner's probe, so it keeps yt-dlp's default."""
    _Ydl.queue = [plays()]
    probe_or_reason("https://www.youtube.com/watch?v=v0", {})

    for key in ("socket_timeout", "extractor_retries", "retries", "fragment_retries"):
        assert key not in _Ydl.calls[0][2]


def test_the_runners_probe_still_raises_what_isnt_a_download_error(ytdl):
    """An extractor bug yt-dlp re-raises raw fails the series and the run.
    Returned as None, the runner would record it as the video's own failure
    and skip that video for probe_retry_days over a bug yt-dlp may fix tomorrow."""
    _Ydl.queue = [RuntimeError("boom")]

    with pytest.raises(RuntimeError, match="boom"):
        probe_or_reason("https://www.youtube.com/watch?v=v0", {})


def test_more_than_one_player_client_is_spelt_the_way_the_form_takes_it(ytdl):
    """Comma-separated, so the form's own check for android finds it."""
    v = check_zeekay([junior_vets(), fails("nope"), fails("nope")],
                     options={"yt_dlp": {"player_client": "android,web"}})

    assert v.playability.player_client == "android,web"


def test_a_video_with_no_title_is_named_by_its_id(ytdl):
    """iview's date-titled shows list no title of their own."""
    src = IviewSource(show="thing")
    _Ydl.queue = [fails("nope", "WD2501H001S00")]

    play = spot_check(src, [Candidate(source="iview", id="WD2501H001S00",
                                      url="https://iview.abc.net.au/video/WD2501H001S00", duration=1500)])

    assert play.failures[0].title == "WD2501H001S00"


def test_a_source_cannot_lift_the_timeout(ytdl):
    """Last in the merge, so nothing a source's options carry beats it."""
    src = IviewSource(show="thing")
    src.ytdl_opts = {"socket_timeout": 600}
    _Ydl.queue = [plays()]
    spot_check(src, [Candidate(source="iview", id="a", url="https://iview.abc.net.au/video/a", title="A")])

    assert probes()[0][2]["socket_timeout"] == SOCKET_TIMEOUT


def test_a_validation_probe_asks_for_metadata_and_never_unlocks_drm(ytdl):
    """download=False and skip_download, the way the runner's probe asks. That
    isn't "nothing downloads": yt-dlp may still test-download a few seconds of a
    format it doubts before picking it, which no fake can show, and which is why
    the README doesn't claim otherwise."""
    check_zeekay([junior_vets(), plays()])

    url, download, opts = probes()[0]
    assert download is False
    assert opts["skip_download"] is True
    assert "allow_unplayable_formats" not in opts


def test_the_listing_is_fetched_once(ytdl):
    """The probe uses what validate() already listed; listing twice would double
    what a save costs and could come back different."""
    check_zeekay([junior_vets(), plays()])
    assert len(listings()) == 1


def test_playability_is_off_unless_asked(ytdl):
    _Ydl.queue = [junior_vets()]
    v = check_source("youtube", {"url": ZEEKAY}, expect="Junior Vets")

    assert probes() == []
    assert v.playability is None


@pytest.mark.parametrize("kind, expect", [("youtube", None), ("youtube", "Junior Vets"),
                                          ("iview", "Walking With Dinosaurs")])
def test_it_is_checked_with_or_without_expect(ytdl, monkeypatch, kind, expect):
    """check_source's three `expect` paths (none, a channel, an address that is
    one show) all fall through to its one exit, and the probe runs there, after
    them, once the row knows whether the series is in the listing at all. This
    checks it happens on each; test_a_channel_that_never_names_the_series_is_not_probed
    is why it can't move back above them."""
    if kind == "iview":
        routes = _iview_routes(_iview_row("WD2501H001S00", "The Orphan", "2026-09-01 20:00:00"))
        monkeypatch.setattr(IviewSource, "_get", lambda self, path: routes.get(path))
        _Ydl.queue = [plays()]
        v = check_source("iview", {"show": "thing"}, expect=expect, probes=PER_SAVE)
    else:
        v = check_zeekay([junior_vets(), plays()], expect=expect)

    assert v.playability is not None
    assert v.playability.state == "plays"


def test_validation_never_touches_the_probe_cache(ytdl, monkeypatch):
    """The fetch loop owns that file and saves it whole at the end of a run.
    A second writer would lose somebody's updates; a reader would show a
    week-old runner failure as if it were this probe's."""
    def untouchable(*a, **k):
        raise AssertionError("validation opened the probe cache")

    for name in ("__init__", "lookup", "record_success", "record_failure", "save"):
        monkeypatch.setattr(probecache.ProbeCache, name, untouchable)

    v = check_zeekay([junior_vets(), plays()])
    assert v.playability.state == "plays"


# ── nothing escapes ────────────────────────────────────────────────────────


def test_an_unexpected_error_from_one_probe_is_that_videos_failure(ytdl):
    """yt-dlp re-raises anything that isn't its own ExtractorError, so an
    extractor bug arrives raw. It's still one video not playing, and the next
    candidate still gets its turn."""
    v = check_zeekay([junior_vets(), RuntimeError("boom"), plays()])

    assert v.ok is True
    assert v.playability.state == "partly"
    assert v.playability.failures[0].reason == "boom"
    assert len(probes()) == 2
    assert v.playability.probed == 2, "the one that raised was made, so it's counted"


def test_a_format_yt_dlp_cannot_parse_is_a_warning(ytdl, monkeypatch):
    """An iview listing never touches yt-dlp, so a bad `format` sails through
    it and only a probe finds it. yt-dlp refuses it in its constructor."""
    routes = _iview_routes(_iview_row("WD2501H001S00", "The Orphan", "2026-09-01 20:00:00"),
                           _iview_row("WD2501H002S00", "Island of Giants", "2026-08-25 20:00:00"))
    monkeypatch.setattr(IviewSource, "_get", lambda self, path: routes.get(path))
    _Ydl.refuse_format = "bv*[height<=720"

    v = check_source("iview", {"show": "thing", "yt_dlp": {"format": "bv*[height<=720"}}, probes=PER_SAVE)

    assert v.playability.state == "unplayable"
    assert v.playability.warns
    # both counted, though YoutubeDL() refused each before it asked for
    # anything: what a save spends is attempts, so the bound can't leak
    assert v.playability.probed == 2
    reason = v.playability.failures[0].reason
    assert reason.startswith("Invalid format specification")
    assert "\n" not in reason and "\t" not in reason, "one line, for a form"


def test_an_error_outside_the_probes_is_unchecked_not_a_crash(ytdl, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(playability_mod, "choose", boom)
    v = check_zeekay([junior_vets()])

    assert v.ok is True
    assert v.playability.state == "unchecked"
    assert "boom" in v.playability.error
    assert not v.playability.warns


# ── what yt-dlp said, as one line a form can show ──────────────────────────


class _ExtractorError(Exception):
    """The shape of yt-dlp's ExtractorError that matters: orig_msg is the bare
    message, str() is the dressed one."""

    def __init__(self, msg, dressed):
        super().__init__(dressed)
        self.orig_msg = msg


def _raised_while_handling(handling, raising):
    try:
        try:
            raise handling
        except type(handling):
            raise raising
    except type(raising) as exc:
        return exc


def test_the_reason_is_the_extractors_own_message():
    """A network failure is the common case, and its DownloadError.exc_info
    holds the *cause* (a TimeoutError, no orig_msg), not the ExtractorError.
    The ExtractorError is the exception being handled when yt-dlp raises."""
    inner = _ExtractorError("Unable to download API page: The read operation timed out",
                            "[youtube] v0: Unable to download API page: The read operation timed out "
                            "(caused by TimeoutError('The read operation timed out'))")
    outer = DownloadError("ERROR: " + str(inner) + "; please report this issue on  https://github.com/yt-dlp/yt-dlp/issues?q=")
    timeout = TimeoutError("The read operation timed out")
    outer.exc_info = (TimeoutError, timeout, None)

    exc = _raised_while_handling(inner, outer)

    assert failure_reason(exc) == "Unable to download API page: The read operation timed out"


def test_the_error_being_handled_wins_when_both_carry_a_message():
    """An extractor that catches one ExtractorError and raises a friendlier one:
    the DownloadError's exc_info still holds the first, __context__ the one
    actually raised. The one raised is what the extractor meant to say."""
    first = _ExtractorError("inner", "[youtube] v0: inner")
    friendlier = _ExtractorError("outer", "[youtube] v0: outer")
    outer = DownloadError("ERROR: [youtube] v0: outer")
    outer.exc_info = (type(first), first, None)

    exc = _raised_while_handling(friendlier, outer)

    assert failure_reason(exc) == "outer"


def test_the_reason_falls_back_to_exc_info_when_nothing_was_being_handled():
    inner = _ExtractorError("Video unavailable", "[youtube] v0: Video unavailable")
    exc = DownloadError("ERROR: [youtube] v0: Video unavailable")
    exc.exc_info = (type(inner), inner, None)

    assert failure_reason(exc) == "Video unavailable"


@pytest.mark.parametrize("text, url, want", [
    ("\x1b[0;31mERROR:\x1b[0m [youtube] abc: Video unavailable", "https://www.youtube.com/watch?v=abc",
     "Video unavailable"),
    ("ERROR: Unable to download webpage: x", None, "Unable to download webpage: x"),
    # no id in the tag, and "Error" is not in the URL: it's part of the message
    ("ERROR: [generic] Error: foo", "https://example.invalid/a", "Error: foo"),
    ("ERROR: [youtube] abc: Unable to download webpage: timed out (caused by TimeoutError('timed out')); "
     "please report this issue on  https://github.com/yt-dlp/yt-dlp/issues?q= , filling out the appropriate "
     "issue template. Confirm you are on the latest version using  yt-dlp -U",
     "https://www.youtube.com/watch?v=abc", "Unable to download webpage: timed out"),
])
def test_the_reason_loses_yt_dlps_terminal_dressing(text, url, want):
    assert failure_reason(DownloadError(text), url) == want


@pytest.mark.parametrize("text, want", [
    # yt-dlp's exact wording (extractor/common.py _login_hint, youtube/_base.py)
    ("ERROR: [youtube] v0: Sign in to confirm you’re not a bot. Use --cookies-from-browser or --cookies for "
     "the authentication. See  https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp  "
     "for how to manually pass cookies. Also see  https://github.com/yt-dlp/yt-dlp/wiki/Extractors"
     "#exporting-youtube-cookies  for tips on effectively exporting YouTube cookies",
     "Sign in to confirm you’re not a bot."),
    ("ERROR: [curiositystream] 1000: This video is only available for registered users. Use --cookies, "
     "--cookies-from-browser, --username and --password, --netrc-cmd, or --netrc (curiositystream) to provide "
     "account credentials. See  https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp  "
     "for how to manually pass cookies",
     "This video is only available for registered users."),
    # not advice: "use" in the middle of a sentence stays
    ("ERROR: [youtube] v0: This video is not available for use in your country",
     "This video is not available for use in your country"),
])
def test_the_reason_loses_advice_for_a_command_line_nobody_is_using(text, want):
    """The form's options are a closed vocabulary; it has no --cookies to offer.
    Its own recovery line is the only one that should show."""
    url = "https://curiositystream.com/video/1000" if "1000" in text else "https://www.youtube.com/watch?v=v0"
    assert failure_reason(DownloadError(text), url) == want


def test_the_advice_comes_off_the_extractors_own_message_too():
    inner = _ExtractorError("Requested format is not available. Use --list-formats for a list of available formats",
                            "[youtube] v0: Requested format is not available. Use --list-formats ...")
    exc = DownloadError("ERROR: " + str(inner))
    exc.exc_info = (type(inner), inner, None)

    assert failure_reason(exc) == "Requested format is not available."


def test_a_long_reason_is_cut_short():
    reason = failure_reason(DownloadError("x" * 1000))
    assert len(reason) <= 300
    assert reason.endswith("…")


def test_the_reason_never_raises_and_the_runners_probe_is_none_as_ever(ytdl):
    """The reason is worked out on every failed probe, the runner's included.
    An exception with an odd shape must still leave the probe answering None,
    not raising where it never used to."""
    odd = DownloadError("ERROR: [youtube] v0: Video unavailable")
    odd.exc_info = 5   # not a tuple: reading it raises TypeError

    assert failure_reason(odd) == "ERROR: [youtube] v0: Video unavailable"

    _Ydl.queue = [odd]
    assert probe_or_reason("https://www.youtube.com/watch?v=v0", {})[0] is None


# ── config ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("raw, want", [({"sonarr": {}}, False), ({"validate_playability": True}, True)])
def test_validate_playability_is_off_unless_config_yml_says_so(tmp_path, monkeypatch, raw, want):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: dict(raw))
    path = tmp_path / "config.yml"
    path.write_text("ignored, safe_load is stubbed", encoding="utf-8")

    assert config_mod.Config.load(path).validate_playability is want


# ── the form ───────────────────────────────────────────────────────────────


def _wont_play(source="youtube", reason="Requested format is not available"):
    return Playability(state="unplayable", source=source, probed=2, failures=[
        Failure("Junior Vets | S1E1", reason),
        Failure("Junior Vets | S1E2", reason),
    ])


def _listed_fine(play):
    """Everything the older checks can say about a source is fine: the only
    thing wrong is whether it plays."""
    return Verdict(ok=True, usable=True, summary="youtube: listed 40 video(s)",
                   titles=["Junior Vets | S1E1"] * 18, counted=40, mentions=18, playability=play)


_ZEEKAY_FORM = {"source_count": "1", "s1_type": "youtube", "s1_value": ZEEKAY}


def _check(body, number):
    """One source's check, on its card: the slot under its address, up to the
    next field."""
    return body.split(f'data-check="{number}">', 1)[1].split('<div class="slot slot-season"', 1)[0]


def _verdicts_section(body):
    """What the save's checks came to: the outcome above the form and each
    source's check on its card. Not the page's head, and not the form's field
    hints, which talk about player clients too."""
    outcome = body.split('<div class="verdicts">', 1)[1].split('<form method="post">', 1)[0]
    checks = [_check(body, n) for n in range(1, body.count('data-check="') + 1)]
    return outcome + "".join(checks)


def _series(tvdb=2, title="Junior Vets"):
    _FakeSonarr.series = [{"tvdbId": tvdb, "title": title, "monitored": True}]


def test_the_form_passes_the_providers_yt_dlp_block(web_client):
    """The runner builds a source with its provider's block under its own
    (runner._plan). A check built without it is checking a different source."""
    client, _, _ = web_client
    _series()
    cfg = web_module.Config.load("config.yml")
    cfg.provider = lambda name: ProviderSpec(ytdl={"player_client": "android"} if name == "youtube" else {})

    client.post("/series/2", data=_ZEEKAY_FORM)

    assert _FakeCheck.calls[0]["ytdl_defaults"] == {"player_client": "android"}


def test_a_playback_warning_renders_and_the_save_still_goes_through(web_client):
    client, config_path, _ = web_client
    _series()
    _FakeCheck.queue = [_listed_fine(_wont_play())]

    first = client.post("/series/2", data=_ZEEKAY_FORM)
    page = first.get_data(as_text=True)
    body = _verdicts_section(page)

    assert first.status_code == 200, "a warning, not a refusal"
    assert body.count('class="verdict warn"') == 2, "the source's row and its playback line"
    hue, mark, text = _playback(page)
    assert (hue, mark) == ("warn", "alert")
    assert [_said(p) for p in _problems(text)] == [
        "\u201cJunior Vets | S1E1\u201d: Requested format is not available",
        "\u201cJunior Vets | S1E2\u201d: Requested format is not available"]
    assert len(_codes(text)) == _REBUILD_THEN_ANDROID, "the rebuild, then the player client"
    assert 'name="confirm" value="1"' in page, "the form offers to save anyway"
    assert "tvdb_id: 2" not in config_path.read_text(encoding="utf-8")

    second = client.post("/series/2", data={**_ZEEKAY_FORM, "confirm": "1"})

    assert second.status_code == 302
    assert "ZeeKayEducation" in config_path.read_text(encoding="utf-8")


def test_dead_videos_do_not_send_you_to_the_player_client(web_client):
    client, _, _ = web_client
    _series()
    play = Playability(state="unplayable", source="youtube", probed=2, failures=[
        Failure("Junior Vets | S1E1", "Private video", about_video=True),
        Failure("Junior Vets | S1E2", "Video unavailable", about_video=True),
    ])
    _FakeCheck.queue = [_listed_fine(play)]

    _, _, text = _playback(client.post("/series/2", data=_ZEEKAY_FORM).get_data(as_text=True))

    assert "Private video" in text
    assert _hint(text) is None and _codes(text) == [], "and sends nobody to a setting or a rebuild"

    limited = Playability(state="unplayable", source="youtube", probed=2, failures=[
        Failure(f.title, f.reason, rate_limited=True) for f in play.failures])
    _FakeCheck.queue = [_listed_fine(limited)]
    _, _, waited = _playback(client.post("/series/2", data=_ZEEKAY_FORM).get_data(as_text=True))
    assert _hint(waited), "a rate limit says to wait"


def test_a_source_already_on_android_is_not_told_to_switch_to_it(web_client):
    """ZeeKay as it's configured today. Its next failure needs another fix."""
    client, _, _ = web_client
    _series()
    play = _wont_play()
    play.player_client = "android"
    _FakeCheck.queue = [_listed_fine(play)]

    _, _, text = _playback(client.post("/series/2", data=_ZEEKAY_FORM).get_data(as_text=True))

    assert len(_codes(text)) == _REBUILD_ONLY, "the rebuild, and no switch to the client it is on"


def test_titles_and_reasons_from_outside_are_escaped(web_client):
    """A listing title and a yt-dlp reason are somebody else's text."""
    client, _, _ = web_client
    _series()
    _FakeCheck.queue = [_listed_fine(_wont_play(reason="<script>alert(1)</script>"))]

    body = _verdicts_section(client.post("/series/2", data=_ZEEKAY_FORM).get_data(as_text=True))

    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;" in body


def test_a_drm_verdict_says_it_will_be_refused(web_client):
    client, _, _ = web_client
    _series()
    play = Playability(state="drm", source="youtube", probed=2, failures=[
        Failure("Junior Vets | S1E1", "This video is DRM protected", drm=True),
        Failure("Junior Vets | S1E2", "This video is DRM protected", drm=True),
    ])
    _FakeCheck.queue = [_listed_fine(play)]

    hue, mark, text = _playback(client.post("/series/2", data=_ZEEKAY_FORM).get_data(as_text=True))

    assert (hue, mark) == ("warn", "alert")
    assert [_said(p) for p in _problems(text)] == [
        "\u201cJunior Vets | S1E1\u201d: This video is DRM protected",
        "\u201cJunior Vets | S1E2\u201d: This video is DRM protected"]
    # a DRM refusal is the design working, so nothing here says how to get
    # round it: no advice line, no player client, no link, on YouTube or anywhere else
    assert _hint(text) is None
    assert _codes(text) == [] and "<a " not in _line(text)


def test_one_dead_video_does_not_stop_a_save(web_client):
    client, config_path, _ = web_client
    _series()
    play = Playability(state="partly", source="youtube", probed=2, played="Junior Vets | S1E2",
                       failures=[Failure("Junior Vets | S1E1", "Private video", about_video=True)])
    _FakeCheck.queue = [_listed_fine(play)]

    resp = client.post("/series/2", data=_ZEEKAY_FORM)

    assert resp.status_code == 302
    assert "ZeeKayEducation" in config_path.read_text(encoding="utf-8")


def test_a_source_the_budget_did_not_reach_says_not_checked(web_client):
    client, _, _ = web_client
    _series()
    def posted(state):
        _FakeCheck.queue = [_listed_fine(_wont_play()),
                            _listed_fine(Playability(state=state, source="youtube"))]
        return client.post("/series/2", data={
            "source_count": "2", "s1_type": "youtube", "s1_value": ZEEKAY,
            "s2_type": "youtube", "s2_value": "https://www.youtube.com/@b",
        }).get_data(as_text=True)

    crashed = _playback(posted("unchecked"), 2)[2]
    page = posted("skipped")

    assert _playback(page, 1)[:2] == ("warn", "alert")
    hue, mark, text = _playback(page, 2)
    assert (hue, mark) == ("none", "minus"), "neither good nor a warning"
    assert _problems(text) == [] and _hint(text) is None, "nothing was probed to report on"
    assert _said(_line(text)) != _said(_line(crashed)), "and not said as a check that crashed is"


def test_the_form_asks_for_probes_only_when_config_yml_does(web_client):
    client, _, _ = web_client
    _series()

    client.post("/series/2", data=_ZEEKAY_FORM)
    assert _FakeCheck.calls[0]["probes"] is None

    web_module.Config.load("config.yml").validate_playability = True
    _FakeCheck.calls = []
    client.post("/series/2", data=_ZEEKAY_FORM)
    assert _FakeCheck.calls[0]["probes"] == PER_SAVE


@pytest.mark.parametrize("first, left", [
    (Playability(state="unplayable", source="youtube", probed=2), 0),
    (Playability(state="plays", source="youtube", probed=1), 1),
    (None, 2),
])
def test_a_save_shares_two_probes_across_its_sources(web_client, first, left):
    """At most two extra requests per save, handed out in the order the runner
    checks the sources."""
    client, _, _ = web_client
    _series()
    web_module.Config.load("config.yml").validate_playability = True
    _FakeCheck.queue = [_listed_fine(first)]

    client.post("/series/2", data={
        "source_count": "2", "s1_type": "youtube", "s1_value": ZEEKAY,
        "s2_type": "youtube", "s2_value": "https://www.youtube.com/@b",
    })

    assert [c["probes"] for c in _FakeCheck.calls] == [PER_SAVE, left]


def test_the_form_passes_the_series_min_duration(web_client):
    client, _, _ = web_client
    _series()

    client.post("/series/2", data={**_ZEEKAY_FORM, "min_duration": "900"})

    assert _FakeCheck.calls[0]["min_duration"] == 900


# ── the form, one playback line at a time ──────────────────────────────────


_NEIGHBOUR = {"s2_type": "youtube", "s2_value": "https://www.youtube.com/@b"}
_PLAYBACK = re.compile(r'<div class="verdict (\w+)">\s*<svg class="i"><use href="#i-([\w-]+)"></use></svg>')


def _playback(body, number=1):
    """Source `number`'s playback line in a rendered form: (hue, mark, text),
    the text running from its mark to the end of that source's check."""
    # past the source's own mark, to the playback line nested under it
    row = _check(body, number).split("</svg>", 1)[1]
    mark = _PLAYBACK.search(row)
    return mark.group(1), mark.group(2), row[mark.end():]


def _line(text):
    """The playback line alone: what _playback gives, up to the samples."""
    return text.split("<details", 1)[0]


def _problems(text):
    """One entry per video the line names as having failed."""
    return re.findall(r'<div class="problem">(.*?)</div>', _line(text), re.S)


def _hint(text):
    """The advice under a line that won't play, or None where there is none."""
    found = re.search(r'<div class="hint">(.*?)</div>', _line(text), re.S)
    return found.group(1) if found else None


def _codes(text):
    """The commands and values the line's advice gives to type."""
    return re.findall(r"<code>(.*?)</code>", _line(text), re.S)


# the rebuild's two commands, and with them the player client to switch to
_REBUILD_ONLY = 2
_REBUILD_THEN_ANDROID = 3


def _said(fragment):
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", fragment).split()))


def _beside_a_warning(client, play):
    """Source 1's playback line as the form draws it: (hue, mark, text).

    Source 2's listing never names the series, so the panel renders whatever
    `play` says, warning or not, and source 2 has no playback line of its own.
    The text runs from source 1's playback mark to source 2's row."""
    _FakeCheck.queue = [_listed_fine(play),
                        Verdict(ok=True, usable=True, summary="youtube: listed 40 video(s)",
                                titles=["Hero Elementary"] * 40, counted=40, mentions=0)]
    body = client.post("/series/2", data={**_ZEEKAY_FORM, "source_count": "2", **_NEIGHBOUR}).get_data(as_text=True)
    return _playback(body, 1)


def test_the_form_says_which_video_played(web_client):
    client, _, _ = web_client
    _series()

    hue, mark, text = _beside_a_warning(client, Playability(state="plays", source="youtube", probed=1,
                                                            played="Junior Vets | S1E1"))

    assert (hue, mark) == ("good", "check")
    assert "&ldquo;Junior Vets | S1E1&rdquo;" in text
    assert _problems(text) == [] and _hint(text) is None


def test_the_form_names_the_dead_video_beside_the_one_that_played(web_client):
    """The brief's "a single video unavailable while another plays", drawn."""
    client, _, _ = web_client
    _series()
    play = Playability(state="partly", source="youtube", probed=2, played="Junior Vets | S1E2",
                       failures=[Failure("Junior Vets | S1E1", "Private video", about_video=True)])

    hue, mark, text = _beside_a_warning(client, play)

    assert (hue, mark) == ("good", "check"), "it plays"
    assert "&ldquo;Junior Vets | S1E2&rdquo;" in _line(text).split('<div class="problem">')[0]
    [dead] = _problems(text)
    assert "&ldquo;Junior Vets | S1E1&rdquo;" in dead and "Private video" in dead


def test_a_drm_video_beside_one_that_played_is_said_to_be_refused(web_client):
    """An iview show can mix DRM'd episodes with clear ones, and the runner
    refuses the DRM'd ones. The row saying Plays mustn't hide that: the DRM'd
    video is not said the way a video that merely didn't play is."""
    client, _, _ = web_client
    _series()

    def drawn(drm):
        play = Playability(state="partly", source="iview", probed=2, played="Island of Giants",
                           failures=[Failure("The Orphan", "This video is DRM protected", drm=drm)])
        return _problems(_beside_a_warning(client, play)[2])

    [refused], [missed] = drawn(True), drawn(False)
    assert "&ldquo;The Orphan&rdquo;" in refused and "This video is DRM protected" in refused
    assert refused != missed


def test_a_drm_row_shows_each_videos_reason(web_client):
    client, _, _ = web_client
    _series()
    play = Playability(state="drm", source="iview", probed=2, failures=[
        Failure("The Orphan", "This video is DRM protected", drm=True),
        Failure("Island of Giants", "yt-dlp marked it DRM-protected", drm=True),
    ])

    hue, mark, text = _beside_a_warning(client, play)

    assert (hue, mark) == ("warn", "alert")
    assert "&ldquo;The Orphan&rdquo;: This video is DRM protected" in text
    assert "&ldquo;Island of Giants&rdquo;: yt-dlp marked it DRM-protected" in text


@pytest.mark.parametrize("play", [
    Playability(state="partly", source="youtube", probed=2, played="Junior Vets | S1E2",
                failures=[Failure("<i>t</i>", "<b>r</b>")]),
    Playability(state="partly", source="iview", probed=2, played="Island of Giants",
                failures=[Failure("<i>t</i>", "<b>r</b>", drm=True)]),
    Playability(state="drm", source="youtube", probed=1, failures=[Failure("<i>t</i>", "<b>r</b>", drm=True)]),
    Playability(state="inconclusive", source="youtube", probed=1,
                failures=[Failure("<i>t</i>", "<b>r</b>", about_video=True)]),
    Playability(state="unchecked", source="youtube", error="<b>r</b>"),
], ids=["partly", "partly-drm", "drm", "inconclusive", "unchecked"])
def test_every_loop_escapes_titles_and_reasons(web_client, play):
    client, _, _ = web_client
    _series()

    _, _, text = _beside_a_warning(client, play)

    assert "<b>r</b>" not in text and "<i>t</i>" not in text
    assert "&lt;b&gt;r&lt;/b&gt;" in text


def test_a_login_that_wont_play_is_sent_to_the_settings_page(web_client):
    client, _, _ = web_client
    _series()
    play = _wont_play(source="curiositystream", reason="curiositystream said: Invalid credentials")

    hue, mark, text = _beside_a_warning(client, play)

    assert (hue, mark) == ("warn", "alert")
    assert 'href="/settings#panel-providers"' in (_hint(text) or ""), "sent to where the login is kept"
    assert _codes(text) == [], "not to a rebuild or a player client"


def test_no_login_says_so_and_where_to_add_one(web_client):
    client, _, _ = web_client
    _series()

    hue, mark, text = _beside_a_warning(client, Playability(state="no-login", source="curiositystream"))

    assert (hue, mark) == ("warn", "alert")
    assert 'href="/settings#panel-providers"' in _line(text)
    assert _problems(text) == [] and _hint(text) is None, "no video was probed to fail"


@pytest.mark.parametrize("play", [
    Playability(state="skipped", source="youtube"),
    Playability(state="unchecked", source="youtube", error="boom"),
    Playability(state="inconclusive", source="youtube", probed=1,
                failures=[Failure("Junior Vets | S1E1", "Private video", about_video=True)]),
], ids=["skipped", "unchecked", "inconclusive"])
def test_a_check_that_says_nothing_about_the_source_has_no_hue(web_client, play):
    """Neither good nor a warning: the resting mark, in a resting ink."""
    client, _, _ = web_client
    _series()

    hue, mark, _ = _beside_a_warning(client, play)

    assert (hue, mark) == ("none", "minus")


def test_a_check_that_fell_over_says_what_it_fell_over_on(web_client):
    client, _, _ = web_client
    _series()

    hue, mark, text = _beside_a_warning(client, Playability(state="unchecked", source="youtube", error="boom"))

    assert (hue, mark) == ("none", "minus")
    said = _said(_line(text))
    assert "boom" in said
    assert not re.search(r"\d", said), "no count of videos probed, since none was"


def test_a_check_that_fell_over_gives_its_error(web_client):
    client, _, _ = web_client
    _series()

    _, _, text = _beside_a_warning(client, Playability(state="unchecked", source="youtube", probed=1,
                                                       error="boom"))

    assert "boom" in _said(_line(text))


def test_the_probes_running_out_after_one_private_video_is_inconclusive(web_client):
    client, _, _ = web_client
    _series()
    play = Playability(state="inconclusive", source="youtube", probed=1,
                       failures=[Failure("Junior Vets | S1E1", "Premieres in 3 hours", about_video=True)])

    hue, mark, text = _beside_a_warning(client, play)

    assert (hue, mark) == ("none", "minus"), "neither good nor a warning"
    assert [_said(p) for p in _problems(text)] == ["\u201cJunior Vets | S1E1\u201d: Premieres in 3 hours"]
    assert _hint(text) is None and _codes(text) == [], "and no fix for a settings problem"


def test_a_settings_failure_beside_a_private_video_still_names_the_player_client(web_client):
    client, _, _ = web_client
    _series()
    play = Playability(state="unplayable", source="youtube", probed=2, failures=[
        Failure("Junior Vets | S1E1", "Private video", about_video=True),
        Failure("Junior Vets | S1E2", "Requested format is not available."),
    ])

    _, _, text = _beside_a_warning(client, play)

    assert len(_codes(text)) == _REBUILD_THEN_ANDROID, "the settings advice, player client and all"


def test_a_source_on_android_and_web_is_not_told_to_switch_to_android(web_client):
    client, _, _ = web_client
    _series()
    play = _wont_play()
    play.player_client = "android,web"

    _, _, text = _beside_a_warning(client, play)

    assert len(_codes(text)) == _REBUILD_ONLY


def test_youtube_asks_for_a_fresh_yt_dlp_before_it_suggests_android(web_client):
    """The web image's yt-dlp never updates; the fetch loop's does, daily. So
    "Requested format is not available" can be the web copy being old while the
    runner downloads the channel fine, and android pins that channel to 360p.
    The version is shown so somebody can tell, and android comes second."""
    client, _, _ = web_client
    _series()

    play = _wont_play(reason="Requested format is not available.")
    play.ytdlp_version = "2026.8.19"

    _, _, text = _beside_a_warning(client, play)

    hint = _hint(text)
    assert '<span class="mono">2026.8.19</span>' in hint
    assert len(_codes(text)) == _REBUILD_THEN_ANDROID
    assert hint.index('<span class="mono">') < hint.index("<code>"), "the version, then the fixes"
    # what is typed, in the order it is to be tried: not copy, so pinned as it is
    assert _codes(text).index("docker compose exec reefarr-web python -m pip install -U yt-dlp") < _codes(text).index("android")


def test_the_version_is_the_one_this_process_would_probe_with(monkeypatch):
    """Read the way __main__._refresh_ytdlp reads it, from the installed
    package, so the form and the fetch loop's log name a version the same way."""
    monkeypatch.setattr(playability_mod.metadata, "version", {"yt-dlp": "2026.8.19"}.__getitem__)

    assert Playability(state="unplayable", source="youtube").ytdlp_version == "2026.8.19"


def test_the_commands_the_form_names_are_ones_that_update_yt_dlp(web_client):
    """`docker compose up -d --build` reuses the cached pip layer, which keeps
    the yt-dlp the image was first built with, and an install from the published
    image has nothing to build. Updating the container's own copy works on both."""
    client, _, _ = web_client
    _series()

    play = _wont_play(source="iview", reason="Unable to download JSON metadata")
    play.ytdlp_version = "2026.8.19"

    _, _, text = _beside_a_warning(client, play)

    assert '<span class="mono">2026.8.19</span>' in _hint(text)
    # the commands somebody types, which are the point of this test: pinned as they are
    assert _codes(text) == ["docker compose exec reefarr-web python -m pip install -U yt-dlp", "docker compose restart reefarr-web"]


def test_a_rate_limit_says_to_wait_not_that_the_videos_are_the_problem(web_client):
    client, _, _ = web_client
    _series()
    reason = "Video unavailable. This content isn't available, try again later."
    play = Playability(state="unplayable", source="youtube", probed=2, failures=[
        Failure("Junior Vets | S1E1", reason, rate_limited=True),
        Failure("Junior Vets | S1E2", reason, rate_limited=True),
    ])

    hue, mark, text = _beside_a_warning(client, play)

    assert (hue, mark) == ("warn", "alert")
    hint = _hint(text)
    assert hint is not None and hint.strip(), "it says what to do"
    assert _codes(text) == [] and "<a " not in hint, "which is to wait: no rebuild, client or setting"


def test_a_rate_limit_on_one_probe_still_gets_the_settings_advice(web_client):
    """The other probe failed on the settings, which is real evidence against
    the source: the rebuild and android advice stays, and the form doesn't say
    the check says nothing. The rate-limited reason is still shown on its row."""
    client, _, _ = web_client
    _series()
    reason = "Video unavailable. This content isn't available, try again later."
    play = Playability(state="unplayable", source="youtube", probed=2, failures=[
        Failure("Junior Vets | S1E1", "Requested format is not available."),
        Failure("Junior Vets | S1E2", reason, rate_limited=True),
    ])

    _, _, text = _beside_a_warning(client, play)

    assert len(_codes(text)) == _REBUILD_THEN_ANDROID, "the rebuild and the player client"
    assert f"&ldquo;Junior Vets | S1E2&rdquo;: {reason}".replace("'", "&#39;") in _problems(text)
