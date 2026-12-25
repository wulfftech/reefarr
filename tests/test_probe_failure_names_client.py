"""A failed YouTube probe says which player client was asked and what it said.

The trap. Measured on a channel of older uploads: with yt-dlp's default player
client every one of 24 matched videos came back `probe failed`, and the reason
under it was "This video is not available". That sends you looking at the
video, when the video is fine: web, web_safari, web_embedded, ios and mweb were
all served no format the selector takes, tv wanted the page reloaded, and
`player_client: android` returned the real title, duration and formats. The
request was the problem, a bare row says nothing about the request, and the fix
(one line of config) is nowhere on screen.

So the row for a failed YouTube probe names the client the probe asked (or
"the default client") and what that client said, and when what it said is one of
the "nothing usable came back" answers it adds that another player client may
work and where the setting is. This is about what the run SAYS. Nothing here
changes what is probed, cached, retried or grabbed, and the client is never
chosen for you.

What is pinned:

* a default-client failure says "the default client", and quotes what it said
* a per-source `player_client` failure names that client, and does not advise
  the client the source already has
* only the "nothing usable" family gets the advice: a private video, a geo-block
  or a rate limit says what it said and nothing more
* the text is one bounded line: capped, URLs and the source's cookie file and
  proxy masked, and a stored login still withheld
* the next run's `(cached)` row names the client as well, and the file keeps only
  the fixed phrase of the "nothing usable" family, never other failures' text,
  and a hand-edited reason is never shown beyond that phrase
* iview and CuriosityStream, whose failures are nothing to do with a player
  client, still read exactly `probe failed`; DRM still reads `DRM protected`
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from helpers import candidate, episode
from test_probecache import make_runner, youtube_spec

from reefarr import ytdlopts
from reefarr.probecache import ProbeCache, cache_key
from reefarr.runner import Plan
from reefarr.sources import base
from yt_dlp.utils import DownloadError

ANDROID = ytdlopts.resolve({"player_client": "android"})
KEY = cache_key("youtube", "vid1")
ANDROID_KEY = cache_key("youtube", "vid1", ANDROID)

NOT_AVAILABLE = "ERROR: [youtube] vid1: This video is not available"
NO_FORMAT = ("ERROR: [youtube] vid1: Requested format is not available. "
             "Use --list-formats for a list of available formats")
RELOAD = "ERROR: [youtube] vid1: The page needs to be reloaded."
PRIVATE = "ERROR: [youtube] vid1: Private video. Sign in if you've been granted access to this video"
GEO = "ERROR: [youtube] vid1: This video is not available in your country"
RATE = "ERROR: [youtube] vid1: Video unavailable. This content isn't available, try again later"


class _Ydl:
    """yt-dlp for this file: every probe raises whatever the test set."""

    error: str = NOT_AVAILABLE
    opts_seen: list = []

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        type(self).opts_seen.append(self.opts)
        raise DownloadError(type(self).error)


@pytest.fixture
def yt(monkeypatch):
    _Ydl.error, _Ydl.opts_seen = NOT_AVAILABLE, []
    monkeypatch.setattr(base, "YoutubeDL", _Ydl)
    yield _Ydl
    _Ydl.error, _Ydl.opts_seen = NOT_AVAILABLE, []


def unprobed(source="youtube", **kw):
    return candidate(source=source, ident="vid1", air=None, resolved=False, **kw)


def fulfil(runner, cand=None):
    ep = episode(air="2026-08-17")
    cand = cand or unprobed()
    return runner._fulfil(youtube_spec(), "Test Show", ep,
                          Plan(assignments={ep.id: (cand, "title-exact")}, listed=1))


# ── the client that was asked ────────────────────────────────────────────────


def test_a_default_client_failure_says_default_client_and_what_it_said(tmp_path, yt):
    result = fulfil(make_runner(tmp_path))

    assert result.status == "failed"  # still a failed probe, only the words are new
    assert result.detail.startswith('probe failed: the default client said "This video is not available"')


def test_a_per_source_player_client_failure_names_that_client(tmp_path, yt):
    yt.error = PRIVATE

    result = fulfil(make_runner(tmp_path), unprobed(ytdl_opts=ANDROID))

    assert result.detail == ('probe failed: player client android said '
                             '"Private video. Sign in if you\'ve been granted access to this video"')
    assert yt.opts_seen[0]["extractor_args"] == {"youtube": {"player_client": ["android"]}}


def test_several_clients_are_named_as_the_source_spelt_them(tmp_path, yt):
    yt.error = PRIVATE
    opts = ytdlopts.resolve({"player_client": "web,ios"})

    result = fulfil(make_runner(tmp_path), unprobed(ytdl_opts=opts))

    assert result.detail.startswith('probe failed: player clients web,ios said "Private video')


def test_a_failure_with_no_reason_still_names_the_client(tmp_path, monkeypatch):
    from reefarr import runner as runner_mod
    monkeypatch.setattr(runner_mod, "probe_or_reason", lambda url, opts=None: (None, None))

    result = fulfil(make_runner(tmp_path))

    assert result.detail == "probe failed: asked the default client"


# ── the advice, and only where it is true ────────────────────────────────────


@pytest.mark.parametrize("error, phrase", [
    (NOT_AVAILABLE, "This video is not available"),
    (NO_FORMAT, "Requested format is not available"),
    (RELOAD, "The page needs to be reloaded"),
    ("ERROR: [youtube] vid1: No video formats found; please report this issue", "No video formats found"),
])
def test_nothing_usable_came_back_says_another_client_may_work(tmp_path, yt, error, phrase):
    yt.error = error

    detail = fulfil(make_runner(tmp_path)).detail

    assert f'the default client said "{phrase}' in detail
    assert "another player client may work" in detail
    assert "player_client: android" in detail
    assert "on the source" in detail


def test_a_source_already_on_android_is_not_told_to_try_android(tmp_path, yt):
    yt.error = NO_FORMAT

    detail = fulfil(make_runner(tmp_path), unprobed(ytdl_opts=ANDROID)).detail

    assert detail.startswith('probe failed: player client android said "Requested format is not available')
    assert "another player client may work" in detail
    assert "player_client: android" not in detail.split("may work", 1)[1]


@pytest.mark.parametrize("error", [PRIVATE, GEO, RATE])
def test_a_failure_about_the_video_or_the_server_gets_no_advice(tmp_path, yt, error):
    yt.error = error

    detail = fulfil(make_runner(tmp_path)).detail

    assert detail.startswith("probe failed: the default client said ")
    assert "may work" not in detail
    assert "player_client" not in detail


# ── one bounded line, and never a secret ─────────────────────────────────────


def test_a_long_reason_is_capped_and_one_line(tmp_path, yt):
    yt.error = "ERROR: [youtube] vid1: Something went sideways\n" + "and on and on " * 200

    detail = fulfil(make_runner(tmp_path)).detail

    assert "\n" not in detail
    assert len(detail) < 260, len(detail)
    assert detail.startswith("probe failed: the default client said ")


def test_a_url_in_what_yt_dlp_said_is_not_carried_onto_the_row(tmp_path, yt):
    yt.error = ("ERROR: [youtube] vid1: Unable to download webpage: HTTP Error 403 "
                "https://rr3---sn.googlevideo.com/videoplayback?sig=SECRETTOKEN123&ip=10.0.0.9")

    detail = fulfil(make_runner(tmp_path)).detail

    assert "SECRETTOKEN123" not in detail
    assert "googlevideo" not in detail
    assert "HTTP Error 403" in detail


def test_the_sources_cookie_file_and_proxy_are_not_carried_onto_the_row(tmp_path, yt):
    opts = dict(ANDROID, cookiefile="/config/cookies/private.txt",
                proxy="socks5://user:hunter2@proxy.invalid:1080")
    yt.error = ("ERROR: [youtube] vid1: Unable to read /config/cookies/private.txt "
                "via socks5://user:hunter2@proxy.invalid:1080")

    detail = fulfil(make_runner(tmp_path), unprobed(ytdl_opts=opts)).detail

    assert "private.txt" not in detail
    assert "hunter2" not in detail
    assert "proxy.invalid" not in detail


def test_a_cookie_file_the_cap_would_cut_through_is_masked_before_the_cut(tmp_path, yt):
    """Masked, then cut. Cut first, a path the cap goes through would no longer equal
    the option's value, and its first half would be printed."""
    path = "/config/cookies/private-cookies.txt"
    yt.error = "ERROR: [youtube] vid1: " + "x" * 80 + f" cannot read {path}"

    detail = fulfil(make_runner(tmp_path), unprobed(ytdl_opts=dict(ANDROID, cookiefile=path))).detail

    assert "cookies" not in detail
    assert "private" not in detail


def test_a_stored_login_is_still_withheld(tmp_path, yt):
    opts = dict(ANDROID, password="hunter2hunter2")
    yt.error = "ERROR: [youtube] vid1: bad login hunter2hunter2"

    detail = fulfil(make_runner(tmp_path), unprobed(ytdl_opts=opts)).detail

    assert "hunter2" not in detail


# ── the next run ─────────────────────────────────────────────────────────────


def test_the_cached_row_names_the_client_and_still_asks_nobody(tmp_path, yt):
    yt.error = NO_FORMAT
    first = make_runner(tmp_path)
    fulfil(first)
    first.cache.save()

    second = make_runner(tmp_path)
    result = fulfil(second)

    assert result.status == "failed"
    assert result.detail.startswith('probe failed (cached): the default client said '
                                    '"Requested format is not available"')
    assert "another player client may work" in result.detail
    assert len(yt.opts_seen) == 1  # the first run's; the second one never asked


def test_a_cached_failure_the_file_kept_no_reason_for_still_names_the_client(tmp_path, yt):
    yt.error = PRIVATE
    runner = make_runner(tmp_path)
    fulfil(runner)

    assert fulfil(runner).detail == "probe failed (cached): asked the default client"
    assert fulfil(runner, unprobed(ytdl_opts=ANDROID)).detail.startswith("probe failed: player client android")


def test_the_cache_keeps_the_nothing_usable_phrase_and_no_other_text(tmp_path):
    path = tmp_path / "probe-cache.json"
    cache = ProbeCache(path)
    cache.record_failure(KEY, "Requested format is not available; got https://cdn.invalid/v?sig=SECRETTOKEN123")
    cache.record_failure(cache_key("youtube", "vid2"), "Unable to download https://cdn.invalid/v?sig=SECRETTOKEN123")
    cache.save()

    text = path.read_text(encoding="utf-8")

    assert "SECRETTOKEN123" not in text
    assert ProbeCache.reason(ProbeCache(path).lookup(KEY, retry_days=7)) == "Requested format is not available"
    assert "reason" not in ProbeCache(path).lookup(cache_key("youtube", "vid2"), retry_days=7)


def test_a_hand_edited_reason_shows_only_the_fixed_phrase(tmp_path, yt):
    path = tmp_path / "probe-cache.json"
    forged = "This video is not available\nINFO fake log line SECRETTOKEN123 " + "x" * 2000
    path.write_text(json.dumps({KEY: {"failed": True, "probed": dt.date.today().isoformat(),
                                      "reason": forged}}), encoding="utf-8")

    result = fulfil(make_runner(tmp_path))

    assert result.status == "failed"
    assert "SECRETTOKEN123" not in result.detail
    assert "fake log line" not in result.detail
    assert "\n" not in result.detail
    assert yt.opts_seen == []  # a failure is a failure however it is worded


def test_a_client_changes_the_cache_slot_so_the_new_client_is_asked(tmp_path, yt):
    """The reason this is safe to say from the cache: a cached failure was made
    by the client its own key names. Switching a source to android is a fresh
    probe, and the row then names android."""
    yt.error = NO_FORMAT
    runner = make_runner(tmp_path)
    assert "the default client" in fulfil(runner).detail
    assert runner.cache.lookup(ANDROID_KEY, retry_days=7) is None

    assert "player client android" in fulfil(runner, unprobed(ytdl_opts=ANDROID)).detail
    assert len(yt.opts_seen) == 2


# ── what it is not said about ────────────────────────────────────────────────


@pytest.mark.parametrize("source", ["iview", "curiositystream"])
def test_a_source_with_no_player_client_still_reads_probe_failed(tmp_path, yt, source):
    yt.error = NOT_AVAILABLE
    runner = make_runner(tmp_path)

    assert fulfil(runner, unprobed(source=source)).detail == "probe failed"
    assert fulfil(runner, unprobed(source=source)).detail == "probe failed (cached)"


def test_drm_still_reads_drm_protected_on_youtube(tmp_path, yt):
    yt.error = "ERROR: [youtube] vid1: This video is DRM protected"
    runner = make_runner(tmp_path)

    assert fulfil(runner).detail == "DRM protected"
    assert fulfil(runner).detail == "DRM protected (cached)"
